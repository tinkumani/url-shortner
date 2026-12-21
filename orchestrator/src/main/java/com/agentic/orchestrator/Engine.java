package com.agentic.orchestrator;

import static com.agentic.orchestrator.Model.Stage.*;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.EnumMap;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class Engine {
    public static final int MAX_RETRIES = 3;
    public record Output(String content, Map<String, String> files) {
        public Output { files = Map.copyOf(files); }
        public static Output text(String content) { return new Output(content, Map.of()); }
    }
    @FunctionalInterface public interface Agent {
        Output generate(Model.Stage stage, Map<Model.Stage, String> upstream, String feedback) throws Exception;
    }
    @FunctionalInterface public interface Human {
        Reply decide(Model.Stage stage, Path artifact) throws Exception;
    }
    @FunctionalInterface public interface TestRunner { void run() throws Exception; }
    public record Reply(String decision, String replacement) {}

    private static final Map<Model.Stage, Set<Model.Stage>> DEPS = Map.of(
            REQUIREMENTS, Set.of(), ARCHITECTURE, Set.of(REQUIREMENTS),
            IMPLEMENTATION, Set.of(ARCHITECTURE), TESTING, Set.of(IMPLEMENTATION),
            DOCUMENTATION, Set.of(ARCHITECTURE), RELEASE_READINESS, Set.of(TESTING, DOCUMENTATION));
    private final Path target, artifacts;
    private final Agent agent, fallback;
    private final Human human;
    private final TestRunner testRunner;
    private final Telemetry telemetry;
    private final boolean ambiguous;
    private final Object testIntegrityLock;
    private final String approver, approvalNote;
    private Map<String, String> initialTestBaselines = Map.of();
    private Map<String, String> expectedTestFiles = Map.of();
    private Model.RunState state = Model.RunState.initial();
    private final Map<Model.Stage, String> approved = new EnumMap<>(Model.Stage.class);

    public Engine(Path target, Path runDirectory, Agent agent, Human human,
                  TestRunner testRunner, boolean ambiguous) throws IOException {
        this(target, runDirectory, agent, null, human, testRunner, ambiguous,
                System.getenv("USER"), null, new Object());
    }

    public Engine(Path target, Path runDirectory, Agent agent, Agent fallback, Human human,
                  TestRunner testRunner, boolean ambiguous, String approver, String approvalNote,
                  Object targetLock) throws IOException {
        if (approver == null || approver.isBlank()) throw new IllegalArgumentException("approver identity is required");
        this.target = target.toAbsolutePath().normalize();
        this.artifacts = runDirectory.toAbsolutePath().normalize().resolve("artifacts");
        if (artifacts.startsWith(this.target)) throw new IllegalArgumentException("run directory must be outside target");
        Files.createDirectories(artifacts);
        this.agent = agent;
        this.fallback = fallback;
        this.human = human;
        this.testRunner = testRunner;
        this.ambiguous = ambiguous;
        this.approver = approver;
        this.approvalNote = approvalNote;
        this.testIntegrityLock = java.util.Objects.requireNonNull(targetLock);
        this.telemetry = new Telemetry(runDirectory);
    }

    public synchronized Model.RunState state() { return state; }
    public Telemetry telemetry() { return telemetry; }
    private Path artifact(Model.Stage stage) { return artifacts.resolve(stage.name().toLowerCase() + ".md"); }
    private synchronized boolean done(Model.Stage stage) {
        return state.statuses().get(stage) == Model.Status.SUCCEEDED;
    }
    private synchronized void status(Model.Stage stage, Model.Status status) { state = state.status(stage, status); }
    private synchronized void hash(Model.Stage stage, String hash) { state = state.artifact(stage, hash); }

    public void run() throws Exception {
        synchronized (testIntegrityLock) {
            initialTestBaselines = Guardrails.captureTestBaselines(target);
            expectedTestFiles = initialTestBaselines;
        }
        Path snapshot = Guardrails.snapshotDirectory(target);
        boolean completed = false;
        boolean restored = false;
        try {
            telemetry.audit("run_started", "orchestrator", null, Map.of());
            schedule();
            verifyTestIntegrity();
            telemetry.audit("run_succeeded", "orchestrator", null, Map.of());
            completed = true;
        } catch (Exception failure) {
            long recoveryStart = System.nanoTime();
            synchronized (this) { state = state.stopped(); }
            telemetry.audit("safe_stop", "orchestrator", null, Map.of("error_type", failure.getClass().getSimpleName()));
            telemetry.rollback();
            try {
                Guardrails.restoreSnapshot(snapshot, target);
                restored = true;
                telemetry.recovered((System.nanoTime() - recoveryStart) / 1e9);
                telemetry.audit("rollback_succeeded", "orchestrator", null, Map.of());
            } catch (Exception rollback) {
                failure.addSuppressed(rollback);
                telemetry.audit("rollback_failed", "orchestrator", null, Map.of("error_type", rollback.getClass().getSimpleName()));
            }
            throw failure;
        } finally {
            try { telemetry.writeMetrics(); }
            finally { if (completed || restored) Guardrails.deleteTree(snapshot.getParent()); }
        }
    }

    private void schedule() throws Exception {
        while (true) {
            if (!done(REQUIREMENTS)) execute(REQUIREMENTS);
            if (ambiguous && !state().hashes().get(REQUIREMENTS).equals(approved.get(REQUIREMENTS)))
                approve(REQUIREMENTS);
            if (!done(ARCHITECTURE)) {
                execute(ARCHITECTURE);
                approve(ARCHITECTURE);
            }
            ExecutorService pool = Executors.newFixedThreadPool(2);
            try {
                CompletableFuture<Void> implementation = done(IMPLEMENTATION)
                        ? CompletableFuture.completedFuture(null)
                        : CompletableFuture.runAsync(() -> unchecked(IMPLEMENTATION), pool);
                CompletableFuture<Void> testing = done(TESTING)
                        ? implementation : implementation.thenRunAsync(() -> unchecked(TESTING), pool);
                CompletableFuture<Void> documentation = done(DOCUMENTATION)
                        ? CompletableFuture.completedFuture(null)
                        : CompletableFuture.runAsync(() -> unchecked(DOCUMENTATION), pool);
                try { CompletableFuture.allOf(testing, documentation).join(); }
                catch (CompletionException e) {
                    if (e.getCause() instanceof Exception cause) throw cause;
                    throw e;
                }
            } finally { pool.shutdown(); }
            if (!done(RELEASE_READINESS)) {
                execute(RELEASE_READINESS);
                approve(RELEASE_READINESS);
            }
            if (java.util.Arrays.stream(Model.Stage.values()).allMatch(this::done)) return;
        }
    }

    private void unchecked(Model.Stage stage) {
        try { execute(stage); }
        catch (Exception e) { throw new CompletionException(e); }
    }

    private void execute(Model.Stage stage) throws Exception {
        verifyTestIntegrity();
        synchronized (this) {
            if (state.safeStop() || DEPS.get(stage).stream().anyMatch(dep -> !done(dep)))
                throw new IllegalStateException("entry gate blocked " + stage);
            state = state.status(stage, Model.Status.RUNNING);
        }
        telemetry.started();
        telemetry.audit("stage_started", "orchestrator", stage, Map.of());
        String feedback = null;
        long firstFailure = 0;
        for (int attempt = 0; attempt <= MAX_RETRIES + (fallback == null ? 0 : 1); attempt++) {
            boolean isFallback = attempt > MAX_RETRIES;
            verifyTestIntegrity();
            if (attempt > 0 && !isFallback) telemetry.retry();
            if (isFallback) {
                telemetry.fallback();
                telemetry.audit("fallback_invoked", "orchestrator", stage, Map.of());
            }
            telemetry.audit("attempt_started", "orchestrator", stage, Map.of("attempt", Integer.toString(attempt + 1)));
            try {
                Map<Model.Stage, String> upstream = new EnumMap<>(Model.Stage.class);
                for (Model.Stage dependency : DEPS.get(stage))
                    upstream.put(dependency, Files.readString(artifact(dependency)));
                Output output;
                if (fallback == null) {
                    output = generateAndValidate(agent, stage, upstream, feedback);
                } else synchronized (testIntegrityLock) {
                    Path attemptSnapshot;
                    try { attemptSnapshot = Guardrails.snapshotDirectory(target); }
                    catch (IOException e) { throw new SecurityException("cannot snapshot target", e); }
                    Map<String, String> testsBefore = expectedTestFiles;
                    boolean cleanup = true;
                    try {
                        output = generateAndValidate(isFallback ? fallback : agent, stage, upstream, feedback);
                    } catch (Exception failure) {
                        verifyTestIntegrityLocked();
                        try {
                            Guardrails.restoreSnapshot(attemptSnapshot, target);
                            expectedTestFiles = testsBefore;
                        } catch (Exception restore) {
                            cleanup = false;
                            failure.addSuppressed(restore);
                            throw new SecurityException("attempt rollback failed; snapshot retained at "
                                    + attemptSnapshot, failure);
                        }
                        throw failure;
                    } finally {
                        if (cleanup) {
                            try { Guardrails.deleteTree(attemptSnapshot.getParent()); }
                            catch (IOException error) { throw new SecurityException("attempt snapshot cleanup failed", error); }
                        }
                    }
                }
                StringBuilder recorded = new StringBuilder(output.content()).append('\n');
                output.files().entrySet().stream().sorted(Map.Entry.comparingByKey())
                        .forEach(entry -> recorded.append(entry.getKey()).append(" sha256=")
                                .append(Model.sha256(entry.getValue())).append('\n'));
                Files.writeString(artifact(stage), recorded, StandardCharsets.UTF_8);
                String digest = Model.sha256(recorded.toString());
                hash(stage, digest);
                status(stage, Model.Status.SUCCEEDED);
                if (attempt == 0) telemetry.firstPass();
                if (firstFailure != 0) telemetry.recovered((System.nanoTime() - firstFailure) / 1e9);
                telemetry.audit("stage_succeeded", "orchestrator", stage, Map.of("hash", digest));
                return;
            } catch (SecurityException e) {
                status(stage, Model.Status.FAILED);
                throw e;
            } catch (Exception e) {
                if (firstFailure == 0) firstFailure = System.nanoTime();
                feedback = e.getClass().getSimpleName() + ": " + e.getMessage();
                telemetry.audit("attempt_failed", "orchestrator", stage, Map.of("error_type", e.getClass().getSimpleName()));
                if (isFallback || (attempt == MAX_RETRIES && fallback == null)) {
                    status(stage, Model.Status.FAILED);
                    throw new IllegalStateException(stage + " exhausted retries", e);
                }
                if (fallback != null && e instanceof Guardrails.PolicyException) attempt = MAX_RETRIES;
            }
        }
    }

    private Output generateAndValidate(Agent selected, Model.Stage stage,
                                       Map<Model.Stage, String> upstream, String feedback) throws Exception {
        Output output;
        long started = System.nanoTime();
        try { output = selected.generate(stage, Map.copyOf(upstream), feedback); }
        finally { telemetry.ai((System.nanoTime() - started) / 1e9); }
        verifyTestIntegrity();
        Guardrails.validateContent(output.content());
        if (!output.files().isEmpty() && stage != IMPLEMENTATION && stage != TESTING && stage != DOCUMENTATION)
            throw new Guardrails.PolicyException("files are not allowed in this stage");
        applyFiles(stage, output.files());
        if (stage == TESTING) runTestGate();
        verifyTestIntegrity();
        return output;
    }

    private void applyFiles(Model.Stage stage, Map<String, String> files) throws IOException {
        synchronized (testIntegrityLock) {
            verifyTestIntegrityLocked();
            Map<String, String> before = expectedTestFiles;
            Set<String> outputTestFiles = new HashSet<>();
            for (var entry : files.entrySet()) {
                Guardrails.validateContent(entry.getValue());
                Path relative = Path.of(entry.getKey()).normalize();
                boolean testOutputPath = isTestOutputPath(relative);
                boolean testFile = Guardrails.isTestFile(relative);
                if ((stage == IMPLEMENTATION && testOutputPath) || (stage == TESTING && !testOutputPath))
                    throw new SecurityException("stage is not permitted to write this path");
                if (stage == DOCUMENTATION && !entry.getKey().equals("openapi.yaml"))
                    throw new Guardrails.PolicyException("documentation may write only openapi.yaml");
                if (stage == IMPLEMENTATION && relative.equals(Path.of("openapi.yaml")))
                    throw new Guardrails.PolicyException("openapi.yaml is reserved for documentation");
                if (testFile) {
                    outputTestFiles.add(relative.toString());
                    if (stage == TESTING && !initialTestBaselines.containsKey(relative.toString())) {
                        try { Guardrails.validateNewTestContent(relative, entry.getValue()); }
                        catch (Guardrails.PolicyException error) { throw new SecurityException(error.getMessage(), error); }
                    }
                }
                Path path;
                try { path = Guardrails.safeDestination(target, entry.getKey()); }
                catch (Guardrails.PolicyException ex) { throw new SecurityException(ex.getMessage(), ex); }
                if (stage == TESTING && Files.exists(path) && !Files.readString(path).equals(entry.getValue()))
                    throw new SecurityException("refusing to overwrite an existing test");
            }
            for (var entry : files.entrySet()) {
                Path path = Guardrails.safeDestination(target, entry.getKey());
                Files.createDirectories(path.getParent());
                Files.writeString(path, entry.getValue(), StandardCharsets.UTF_8);
            }

            Map<String, String> actual;
            try { actual = Guardrails.discoverTestFiles(target); }
            catch (IOException error) { throw new SecurityException("unable to discover target tests", error); }
            verifyExpectedTestsPresent(before, actual);
            Set<String> added = new HashSet<>(actual.keySet());
            added.removeAll(before.keySet());
            if (stage != TESTING && !added.isEmpty())
                throw new SecurityException("stage added target tests outside the testing stage");
            Set<String> allowedNewFiles = new HashSet<>(outputTestFiles);
            allowedNewFiles.removeAll(before.keySet());
            if (!added.equals(allowedNewFiles))
                throw new SecurityException("testing stage changed target test paths outside its output");
            for (String file : added) {
                try {
                    Guardrails.validateNewTestContent(Path.of(file), Files.readString(target.resolve(file)));
                } catch (Guardrails.PolicyException error) {
                    throw new SecurityException(error.getMessage(), error);
                }
            }
            expectedTestFiles = actual;
        }
    }

    private void runTestGate() throws Exception {
        Map<String, String> before;
        synchronized (testIntegrityLock) {
            verifyTestIntegrityLocked();
            before = Map.copyOf(expectedTestFiles);
        }
        Exception testFailure = null;
        try {
            testRunner.run();
        } catch (Exception failure) {
            testFailure = failure;
        }
        try {
            synchronized (testIntegrityLock) {
                Guardrails.verifyTestFiles(target, before);
            }
        } catch (IOException | SecurityException integrityFailure) {
            SecurityException failure = new SecurityException("target tests changed during test execution", integrityFailure);
            if (testFailure != null) failure.addSuppressed(testFailure);
            throw failure;
        }
        if (testFailure != null) throw new SecurityException("mandatory target tests failed", testFailure);
    }

    private void verifyTestIntegrity() {
        synchronized (testIntegrityLock) { verifyTestIntegrityLocked(); }
    }

    private void verifyTestIntegrityLocked() {
        try {
            Guardrails.verifyTestFiles(target, expectedTestFiles);
        } catch (IOException error) {
            throw new SecurityException("target test integrity check failed", error);
        }
    }

    private static void verifyExpectedTestsPresent(Map<String, String> expected, Map<String, String> actual) {
        for (var entry : expected.entrySet()) {
            if (!entry.getValue().equals(actual.get(entry.getKey())))
                throw new SecurityException("pre-existing target test changed or was deleted: " + entry.getKey());
        }
    }

    private static boolean isTestOutputPath(Path relative) {
        return relative.startsWith(Path.of("src", "test")) || Guardrails.isTestFile(relative);
    }

    private void approve(Model.Stage stage) throws Exception {
        Map<Model.Stage, String> before = existingHashes();
        while (true) {
            long start = System.nanoTime();
            Reply reply;
            try { reply = human.decide(stage, artifact(stage)); }
            finally { telemetry.human((System.nanoTime() - start) / 1e9); }
            String decision = reply.decision();
            telemetry.audit("human_approval", "human", stage, Map.of("decision", decision));
            if ("n".equals(decision)) throw new SecurityException("human rejected " + stage);
            if ("edit".equals(decision)) {
                Guardrails.validateContent(reply.replacement());
                Files.writeString(artifact(stage), reply.replacement());
                continue;
            }
            if (!"y".equals(decision)) throw new IllegalArgumentException("invalid decision");
            break;
        }
        Guardrails.validateContent(Files.readString(artifact(stage)));
        Map<Model.Stage, String> after = existingHashes();
        for (var entry : after.entrySet()) {
            if (!entry.getValue().equals(before.get(entry.getKey()))) {
                Model.Stage changed = entry.getKey();
                hash(changed, entry.getValue());
                telemetry.audit("artifact_hash_drift", "human", changed, Map.of(
                        "old_hash", before.getOrDefault(changed, ""), "new_hash", entry.getValue()));
                for (Model.Stage dependent : downstream(changed)) {
                    status(dependent, Model.Status.PENDING);
                    telemetry.audit("node_invalidated", "orchestrator", dependent, Map.of("cause", changed.name()));
                }
            }
        }
        String digest = after.get(stage);
        approved.put(stage, digest);
        Map<String, String> approval = new HashMap<>();
        approval.put("approver_id", approver);
        if (approvalNote != null && !approvalNote.isBlank()) approval.put("note", approvalNote);
        telemetry.audit("human_approved", "human", stage, approval);
        synchronized (this) {
            state = state.artifact(stage, digest).decision(new Model.Decision(stage, "human", "y", digest, Instant.now()));
        }
    }

    private Map<Model.Stage, String> existingHashes() throws IOException {
        Map<Model.Stage, String> hashes = new EnumMap<>(Model.Stage.class);
        for (Model.Stage stage : Model.Stage.values()) {
            if (Files.exists(artifact(stage))) hashes.put(stage, Model.sha256(Files.readString(artifact(stage))));
        }
        return hashes;
    }

    private static Set<Model.Stage> downstream(Model.Stage stage) {
        Set<Model.Stage> result = EnumSet.noneOf(Model.Stage.class);
        boolean changed;
        do {
            changed = false;
            for (Model.Stage candidate : Model.Stage.values()) {
                if (!result.contains(candidate) && (DEPS.get(candidate).contains(stage)
                        || DEPS.get(candidate).stream().anyMatch(result::contains)))
                    changed |= result.add(candidate);
            }
        } while (changed);
        return result;
    }
}
