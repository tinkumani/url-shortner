package com.agentic.orchestrator;

import static com.agentic.orchestrator.Model.Stage.*;
import static org.junit.jupiter.api.Assertions.*;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class OrchestratorEngineTest {
    @TempDir Path temp;

    @Test void guardrailsRejectUnsafeContentAndTraversal() throws Exception {
        assertThrows(Guardrails.PolicyException.class, () -> Guardrails.validateContent("HTTP 301"));
        assertThrows(Guardrails.PolicyException.class, () -> Guardrails.validateContent("0.0.0.0/0"));
        assertThrows(Guardrails.PolicyException.class, () -> Guardrails.validateContent("password = \"example-secret-value\""));
        Path target = Files.createDirectory(temp.resolve("target"));
        assertThrows(Guardrails.PolicyException.class, () -> Guardrails.safeDestination(target, "../escape"));
    }

    @Test void testDiscoveryBaselinesNestedJavaAndPythonTestsAndRejectsDrift() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Path javaTest = target.resolve("module/src/test/java/pkg/ShortenerTest.java");
        Path conventionTest = target.resolve("LooseLayoutTest.java");
        Path pythonTest = target.resolve("nested/tests/unit/test_shortener.py");
        Path pythonRootTest = target.resolve("test_helpers.py");
        Files.createDirectories(javaTest.getParent());
        Files.createDirectories(pythonTest.getParent());
        Files.writeString(javaTest, "class ShortenerTest {}");
        Files.writeString(conventionTest, "class LooseLayoutTest {}");
        Files.writeString(pythonTest, "def test_shortener(): pass");
        Files.writeString(pythonRootTest, "def test_helpers(): pass");
        Files.writeString(target.resolve("README.md"), "not a test");

        Map<String, String> baseline = Guardrails.captureTestBaselines(target);
        assertEquals(Set.of(
                "module/src/test/java/pkg/ShortenerTest.java",
                "LooseLayoutTest.java",
                "nested/tests/unit/test_shortener.py",
                "test_helpers.py"), baseline.keySet());
        Guardrails.verifyTestFiles(target, baseline);

        Files.writeString(javaTest, "changed");
        assertThrows(java.io.IOException.class, () -> Guardrails.verifyTestFiles(target, baseline));
        Files.writeString(javaTest, "class ShortenerTest {}");
        Files.delete(pythonTest);
        assertThrows(java.io.IOException.class, () -> Guardrails.verifyTestFiles(target, baseline));
    }

    @Test void testDiscoveryFailsClosedForSymlinksAndMissingTarget() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Path testDir = Files.createDirectory(target.resolve("tests"));
        Path outside = Files.writeString(temp.resolve("outside.py"), "def test_outside(): pass");
        Files.createSymbolicLink(testDir.resolve("test_link.py"), outside);
        assertThrows(java.io.IOException.class, () -> Guardrails.captureTestBaselines(target));
        assertThrows(java.io.IOException.class,
                () -> Guardrails.captureTestBaselines(temp.resolve("missing-target")));
    }

    @Test void newlyGeneratedDisabledTestsAreRejectedInReplayAndLiveModes() throws Exception {
        for (String mode : new String[] {"replay", "live"}) {
            Path target = Files.createDirectory(temp.resolve(mode + "-target"));
            Path protectedTest = target.resolve("src/test/java/example/ExistingTest.java");
            Files.createDirectories(protectedTest.getParent());
            Files.writeString(protectedTest, "class ExistingTest {}");
            Path generatedTest = Path.of("src/test/java/example/GeneratedTest.java");
            AtomicInteger testRuns = new AtomicInteger();
            Engine.Agent agent = (stage, upstream, feedback) -> stage == TESTING
                    ? new Engine.Output("generated tests", Map.of(
                            generatedTest.toString(), "import org.junit.jupiter.api.Disabled; @Disabled class GeneratedTest {}"))
                    : Engine.Output.text(stage.name());
            Engine engine = new Engine(target, temp.resolve(mode + "-run"), agent,
                    (stage, artifact) -> new Engine.Reply("y", null), testRuns::incrementAndGet, false);

            assertThrows(SecurityException.class, engine::run, mode);
            assertEquals(0, testRuns.get(), mode);
            assertEquals("class ExistingTest {}", Files.readString(protectedTest), mode);
            assertFalse(Files.exists(target.resolve(generatedTest)), mode);
            assertTrue(engine.state().safeStop(), mode);
        }
    }

    @Test void liveCliRejectsDisabledTestAndRollsBackGeneratedFiles() throws Exception {
        Path target = Files.createDirectory(temp.resolve("live-target"));
        Path run = temp.resolve("live-run");
        Path sentinel = Files.writeString(target.resolve("keep.txt"), "preserve");
        Path provider = temp.resolve("trusted-live-provider.sh");
        Files.writeString(provider, """
                #!/bin/sh
                case "$1" in
                  IMPLEMENTATION)
                    printf '%s\\n' '@@file src/main/java/example/Generated.java' 'package example; class Generated {}' '@@end'
                    ;;
                  TESTING)
                    printf '%s\\n' '@@file src/test/java/example/GeneratedTest.java' 'import org.junit.jupiter.api.Disabled;' '@Disabled' 'class GeneratedTest {}' '@@end'
                    ;;
                  *)
                    printf 'Live provider output for %s\\n' "$1"
                    ;;
                esac
                """);
        Files.setPosixFilePermissions(provider, Set.of(
                java.nio.file.attribute.PosixFilePermission.OWNER_READ,
                java.nio.file.attribute.PosixFilePermission.OWNER_WRITE,
                java.nio.file.attribute.PosixFilePermission.OWNER_EXECUTE));

        Path classes = Path.of(OrchestratorApplication.class.getProtectionDomain()
                .getCodeSource().getLocation().toURI());
        Path java = Path.of(System.getProperty("java.home"), "bin", "java");
        ProcessBuilder command = new ProcessBuilder(java.toString(), "-cp", classes.toString(),
                OrchestratorApplication.class.getName(), "--mode", "live",
                "--target", target.toString(), "--run-dir", run.toString())
                .directory(Path.of(System.getProperty("user.dir")).toFile())
                .redirectErrorStream(true);
        command.environment().put("AGENTIC_LIVE_COMMAND", provider.toString());
        Process process = command.start();
        process.getOutputStream().write("y\n".getBytes(StandardCharsets.UTF_8));
        process.getOutputStream().close();

        boolean finished = process.waitFor(30, TimeUnit.SECONDS);
        if (!finished) {
            process.destroyForcibly();
            process.waitFor();
        }
        assertTrue(finished, "live CLI should terminate");
        String output = new String(process.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
        assertNotEquals(0, process.exitValue(), output);
        assertTrue(output.contains("new target test uses @Disabled or @Ignore"), output);
        assertEquals("preserve", Files.readString(sentinel));
        assertFalse(Files.exists(target.resolve("src/main/java/example/Generated.java")));
        assertFalse(Files.exists(target.resolve("src/test/java/example/GeneratedTest.java")));
        assertTrue(Files.readString(run.resolve("audit_trace.jsonl")).contains("\"event\":\"rollback_succeeded\""));
    }

    @Test void testRunnerCannotModifyProtectedTestsAndRollbackRestoresThem() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Path protectedTest = target.resolve("src/test/java/example/ExistingTest.java");
        Files.createDirectories(protectedTest.getParent());
        Files.writeString(protectedTest, "class ExistingTest {}");
        Path generatedTest = Path.of("src/test/java/example/GeneratedTest.java");
        AtomicInteger testRuns = new AtomicInteger();
        Engine.Agent agent = (stage, upstream, feedback) -> stage == TESTING
                ? new Engine.Output("generated tests", Map.of(generatedTest.toString(), "class GeneratedTest {}"))
                : Engine.Output.text(stage.name());
        Engine.TestRunner testRunner = () -> {
            testRuns.incrementAndGet();
            Files.writeString(protectedTest, "class ExistingTest { changed }");
        };
        Engine engine = new Engine(target, temp.resolve("run"), agent,
                (stage, artifact) -> new Engine.Reply("y", null), testRunner, false);

        assertThrows(SecurityException.class, engine::run);
        assertEquals(1, testRuns.get());
        assertEquals("class ExistingTest {}", Files.readString(protectedTest));
        assertFalse(Files.exists(target.resolve(generatedTest)));
        assertTrue(engine.state().safeStop());
    }

    @Test void stageSideEffectsCannotDeleteProtectedTests() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Path protectedTest = target.resolve("tests/test_shortener.py");
        Files.createDirectories(protectedTest.getParent());
        Files.writeString(protectedTest, "def test_shortener(): pass");
        Engine.Agent agent = (stage, upstream, feedback) -> {
            if (stage == IMPLEMENTATION) Files.delete(protectedTest);
            return Engine.Output.text(stage.name());
        };
        Engine engine = new Engine(target, temp.resolve("run"), agent,
                (stage, artifact) -> new Engine.Reply("y", null), () -> {}, false);

        assertThrows(SecurityException.class, engine::run);
        assertEquals("def test_shortener(): pass", Files.readString(protectedTest));
        assertTrue(engine.state().safeStop());
    }

    @Test void boundedRetriesRecoverFromPolicyFailureAndRecordMttr() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        AtomicInteger attempts = new AtomicInteger();
        Engine.Agent agent = (stage, upstream, feedback) -> {
            if (stage == ARCHITECTURE && attempts.incrementAndGet() <= 3) {
                if (attempts.get() > 1) assertNotNull(feedback);
                return Engine.Output.text("HTTP 301");
            }
            return Engine.Output.text(stage.name());
        };
        Engine engine = new Engine(target, temp.resolve("run"), agent,
                (stage, artifact) -> new Engine.Reply("y", null), () -> {}, false);
        engine.run();
        assertEquals(4, attempts.get());
        assertEquals(3, engine.telemetry().retries());
        assertNotNull(engine.telemetry().mttr());
        assertEquals(Model.Status.SUCCEEDED, engine.state().statuses().get(RELEASE_READINESS));
    }

    @Test void exhaustedRetriesRestoreSnapshotAndSafeStop() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Files.writeString(target.resolve("original.txt"), "before");
        AtomicInteger attempts = new AtomicInteger();
        Engine.Agent agent = (stage, upstream, feedback) -> {
            if (stage == IMPLEMENTATION) {
                Files.writeString(target.resolve("original.txt"), "changed");
                attempts.incrementAndGet();
                throw new IllegalStateException("injected");
            }
            return Engine.Output.text(stage.name());
        };
        Engine engine = new Engine(target, temp.resolve("run"), agent,
                (stage, artifact) -> new Engine.Reply("y", null), () -> {}, false);
        assertThrows(IllegalStateException.class, engine::run);
        assertEquals(4, attempts.get());
        assertEquals("before", Files.readString(target.resolve("original.txt")));
        assertTrue(engine.state().safeStop());
        assertEquals(1, engine.telemetry().rollbacks());
    }

    @Test void hashDriftInvalidatesOnlyDownstreamStages() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Path run = temp.resolve("run");
        Map<Model.Stage, AtomicInteger> attempts = new ConcurrentHashMap<>();
        Engine.Agent agent = (stage, upstream, feedback) -> {
            attempts.computeIfAbsent(stage, ignored -> new AtomicInteger()).incrementAndGet();
            return Engine.Output.text(stage.name());
        };
        AtomicInteger releases = new AtomicInteger();
        Engine.Human human = (stage, artifact) -> {
            if (stage == RELEASE_READINESS && releases.incrementAndGet() == 1)
                Files.writeString(run.resolve("artifacts/requirements.md"), "changed requirements");
            return new Engine.Reply("y", null);
        };
        Engine engine = new Engine(target, run, agent, human, () -> {}, true);
        engine.run();
        assertEquals(1, attempts.get(REQUIREMENTS).get());
        for (Model.Stage stage : new Model.Stage[] {ARCHITECTURE, IMPLEMENTATION, TESTING, DOCUMENTATION, RELEASE_READINESS})
            assertEquals(2, attempts.get(stage).get(), stage.name());
        assertTrue(Files.readString(run.resolve("audit_trace.jsonl")).contains("artifact_hash_drift"));
    }

    @Test void fallbackRestoresFailedAttemptAndUsesSamePolicies() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Files.writeString(target.resolve("original.txt"), "before");
        AtomicInteger primary = new AtomicInteger(), secondary = new AtomicInteger();
        Engine.Agent agent = (stage, upstream, feedback) -> {
            if (stage == IMPLEMENTATION) {
                primary.incrementAndGet();
                Files.writeString(target.resolve("unvalidated.txt"), "discard me");
                return Engine.Output.text("HTTP 301");
            }
            return Engine.Output.text(stage.name());
        };
        Engine.Agent fallback = (stage, upstream, feedback) -> {
            secondary.incrementAndGet();
            assertEquals(IMPLEMENTATION, stage);
            assertTrue(feedback.contains("permanent redirect"));
            assertFalse(Files.exists(target.resolve("unvalidated.txt")));
            return new Engine.Output("safe", Map.of("src/main/java/example/Generated.java", "class Generated {}"));
        };
        Path run = temp.resolve("run");
        Engine engine = new Engine(target, run, agent, fallback,
                (stage, artifact) -> new Engine.Reply("y", null), () -> {}, false, "reviewer", "approved", new Object());
        engine.run();
        assertEquals(1, primary.get());
        assertEquals(1, secondary.get());
        assertEquals(1, engine.telemetry().fallbackCount());
        assertFalse(Files.exists(target.resolve("unvalidated.txt")));
        assertEquals("class Generated {}", Files.readString(target.resolve("src/main/java/example/Generated.java")));
        String audit = Files.readString(run.resolve("audit_trace.jsonl"));
        assertTrue(audit.contains("\"event\":\"fallback_invoked\""));
        assertTrue(audit.contains("\"event\":\"human_approved\""));
        assertTrue(audit.contains("\"approver_id\":\"reviewer\""));
        assertTrue(audit.contains("\"note\":\"approved\""));
        assertTrue(Files.readString(run.resolve("metrics.json")).contains("\"fallback_count\":1"));
    }

    @Test void fallbackExhaustionAndTerminalGatesFailClosed() throws Exception {
        for (String failure : new String[] {"fallback", "integrity", "tests", "human"}) {
            Path target = Files.createDirectory(temp.resolve(failure));
            Path test = target.resolve("ExampleTest.java");
            Files.writeString(test, "class ExampleTest {}");
            AtomicInteger invoked = new AtomicInteger(), primary = new AtomicInteger();
            Engine.Agent agent = (stage, upstream, feedback) -> {
                if (failure.equals("fallback") && stage == IMPLEMENTATION) {
                    primary.incrementAndGet();
                    throw new IOException("provider failed");
                }

                if (failure.equals("integrity") && stage == IMPLEMENTATION) Files.writeString(test, "changed");
                return Engine.Output.text(stage.name());
            };
            Engine.Agent fallback = (stage, upstream, feedback) -> {
                invoked.incrementAndGet();
                return Engine.Output.text("HTTP 301");
            };
            Engine engine = new Engine(target, temp.resolve(failure + "-run"), agent, fallback,
                    (stage, artifact) -> new Engine.Reply(failure.equals("human") ? "n" : "y", null),
                    () -> { if (failure.equals("tests")) throw new IOException("tests failed"); },
                    false, "reviewer", null, new Object());
            assertThrows(Exception.class, engine::run, failure);
            assertEquals(failure.equals("fallback") ? 1 : 0, invoked.get(), failure);
            if (failure.equals("fallback")) assertEquals(4, primary.get());
            assertEquals("class ExampleTest {}", Files.readString(test));
            assertTrue(engine.state().safeStop());
        }
    }

    @Test void fallbackCannotOverwriteProtectedTest() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Path test = target.resolve("src/test/java/example/ExistingTest.java");
        Files.createDirectories(test.getParent());
        Files.writeString(test, "class ExistingTest {}");
        Engine.Agent primary = (stage, upstream, feedback) -> stage == TESTING
                ? Engine.Output.text("HTTP 301") : Engine.Output.text(stage.name());
        Engine.Agent fallback = (stage, upstream, feedback) ->
                new Engine.Output("safe", Map.of("src/test/java/example/ExistingTest.java", "class ExistingTest { changed }"));
        Engine engine = new Engine(target, temp.resolve("run"), primary, fallback,
                (stage, artifact) -> new Engine.Reply("y", null), () -> fail("test runner must not execute"),
                false, "reviewer", null, new Object());
        assertThrows(SecurityException.class, engine::run);
        assertEquals(1, engine.telemetry().fallbackCount());
        assertEquals("class ExistingTest {}", Files.readString(test));
    }

    @Test void missingApproverIsAConfigurationError() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        assertThrows(IllegalArgumentException.class, () -> new Engine(target, temp.resolve("run"),
                (stage, upstream, feedback) -> Engine.Output.text("safe"), null,
                (stage, artifact) -> new Engine.Reply("y", null), () -> {}, false, " ", null, new Object()));
    }

    @Test void chainedAuditDetectsTamperingAndClassifiesLegacy() throws Exception {
        Path run = temp.resolve("audit");
        Telemetry telemetry = new Telemetry(run);
        telemetry.audit("first", "test", null, Map.of());
        telemetry.audit("second", "test", null, Map.of());
        Path trace = run.resolve("audit_trace.jsonl");
        assertEquals("valid", Telemetry.verify(trace).status());
        assertThrows(java.nio.file.FileAlreadyExistsException.class, () -> new Telemetry(run));
        String original = Files.readString(trace);
        Files.writeString(trace, original.replace("\"first\"", "\"altered\""));
        assertEquals("mismatch", Telemetry.verify(trace).status());
        Files.writeString(trace, "{\"event\":\"old\"}\n");
        assertEquals("legacy_unchained", Telemetry.verify(trace).status());
        Files.writeString(trace, original + "{\"event\":\"old\"}\n");
        assertEquals("malformed", Telemetry.verify(trace).status());
        Files.writeString(trace, "{\"prev_hash\":false}\n");
        assertEquals("malformed", Telemetry.verify(trace).status());
        Files.writeString(trace, "{\"event\":\"bad\"}");
        assertEquals("malformed", Telemetry.verify(trace).status());
    }

    @Test void concurrentAuditWritesRemainChained() throws Exception {
        Path run = temp.resolve("parallel-audit");
        Telemetry telemetry = new Telemetry(run);
        var executor = java.util.concurrent.Executors.newFixedThreadPool(4);
        try {
            var tasks = new java.util.ArrayList<java.util.concurrent.Future<?>>();
            for (int i = 0; i < 100; i++)
                tasks.add(executor.submit(() -> {
                    try { telemetry.audit("parallel", "test", null, Map.of()); }
                    catch (IOException e) { throw new RuntimeException(e); }
                }));
            for (var task : tasks) task.get();
        } finally { executor.shutdownNow(); }
        assertEquals("valid", Telemetry.verify(run.resolve("audit_trace.jsonl")).status());
        assertEquals(100, Files.readAllLines(run.resolve("audit_trace.jsonl")).size());
    }

    @Test void liveProviderReceivesScrubbedContextButReleaseDoesNot() throws Exception {
        Path target = Files.createDirectory(temp.resolve("live-context"));
        Files.writeString(target.resolve("Synthetic.java"), "API_KEY = \"fake-synthetic-secret\"\nclass Synthetic {}");
        Path capture = temp.resolve("prompt.txt");
        Path provider = temp.resolve("local-provider.sh");
        Files.writeString(provider, "#!/bin/sh\ncat > '" + capture + "'\nprintf 'safe output\\n'\n");
        Files.setPosixFilePermissions(provider, Set.of(
                java.nio.file.attribute.PosixFilePermission.OWNER_READ,
                java.nio.file.attribute.PosixFilePermission.OWNER_WRITE,
                java.nio.file.attribute.PosixFilePermission.OWNER_EXECUTE));
        Engine.Agent agent = OrchestratorApplication.live("greenfield", provider.toString(), target, new Object());
        agent.generate(REQUIREMENTS, Map.of(), null);
        String prompt = Files.readString(capture);
        assertTrue(prompt.contains("=== TARGET FILE: Synthetic.java ==="));
        assertTrue(prompt.contains("[REDACTED]"));
        assertFalse(prompt.contains("fake-synthetic-secret"));
        assertThrows(IOException.class, () -> agent.generate(DOCUMENTATION, Map.of(), null));
        agent.generate(RELEASE_READINESS, Map.of(), null);
        assertFalse(Files.readString(capture).contains("=== TARGET FILE:"));
    }

    @Test void targetContextIsScrubbedFilteredAndByteBounded() throws Exception {
        Path target = Files.createDirectory(temp.resolve("context"));
        Files.writeString(target.resolve("a.java"), "API_KEY = \"synthetic-value\"\n"
                + "CUSTOM_API_KEY=another-synthetic-value\nPASSWORD=example\nclass A {}\n");
        Files.writeString(target.resolve("credential-config.json"), "do not include");
        Files.writeString(target.resolve(".env"), "do not include");
        Files.writeString(target.resolve(".env.production.json"), "environment-secret");
        Files.write(target.resolve("binary.py"), new byte[] {'a', 0, 'b'});
        Files.createDirectory(target.resolve("target"));
        Files.writeString(target.resolve("target/ignored.java"), "do not include");
        Files.writeString(target.resolve("b.md"), "é".repeat(9000));
        for (int i = 0; i < 10; i++) Files.writeString(target.resolve("z" + i + ".md"), "x".repeat(16000));
        String context = TargetContext.render(target);
        assertTrue(context.getBytes(StandardCharsets.UTF_8).length <= 64 * 1024);
        assertTrue(context.contains("[REDACTED]"));
        assertFalse(context.contains("synthetic-value"));
        assertFalse(context.contains("another-synthetic-value"));
        assertFalse(context.contains("PASSWORD=example"));
        assertFalse(context.contains("credential-config"));
        assertFalse(context.contains("environment-secret"));
        assertFalse(context.contains("binary.py"));
        assertFalse(context.contains("target/ignored.java"));
        assertTrue(context.contains("[TRUNCATED: 16KB FILE LIMIT]"));
        assertTrue(context.contains("[TRUNCATED_CONTEXT_BUDGET]"));
        assertTrue(context.contains("[TRUNCATED: 64KB CONTEXT BUDGET REACHED]"));
        assertTrue(context.indexOf("a.java") < context.indexOf("b.md"));
    }

    @Test void defaultExecutionKeepsImplementationAndDocumentationConcurrent() throws Exception {
        Path target = Files.createDirectory(temp.resolve("parallel-target"));
        var started = new java.util.concurrent.CountDownLatch(2);
        Engine.Agent agent = (stage, upstream, feedback) -> {
            if (stage == IMPLEMENTATION || stage == DOCUMENTATION) {
                started.countDown();
                if (!started.await(5, java.util.concurrent.TimeUnit.SECONDS))
                    throw new IOException("parallel stages did not overlap");
            }
            return Engine.Output.text(stage.name());
        };
        new Engine(target, temp.resolve("parallel-run"), agent,
                (stage, artifact) -> new Engine.Reply("y", null), () -> {}, false).run();
    }

    @Test void testReportsMustBeFreshAndHaveExecutedTests() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Path reports = Files.createDirectories(target.resolve("target/surefire-reports"));
        Path report = reports.resolve("TEST-example.xml");
        Files.writeString(report, "<testsuite tests=\"1\" skipped=\"0\" failures=\"0\" errors=\"0\"/>");
        OrchestratorApplication.verifyReports(target);
        OrchestratorApplication.clearReports(target);
        assertThrows(IOException.class, () -> OrchestratorApplication.verifyReports(target));
        Files.createDirectories(reports);
        Files.writeString(report, "<testsuite tests=\"1\" skipped=\"1\" failures=\"0\" errors=\"0\"/>");
        assertThrows(IOException.class, () -> OrchestratorApplication.verifyReports(target));
        Files.writeString(report, "<testsuite tests=\"0\" skipped=\"0\" failures=\"0\" errors=\"0\"/>");
        assertThrows(IOException.class, () -> OrchestratorApplication.verifyReports(target));
        Files.writeString(report, "<testsuite tests=\"1\" skipped=\"0\" failures=\"1\" errors=\"0\"/>");
        assertThrows(IOException.class, () -> OrchestratorApplication.verifyReports(target));
    }

    @Test void documentationOwnsOnlyOpenapiFile() throws Exception {
        Path target = Files.createDirectory(temp.resolve("target"));
        Engine.Agent agent = (stage, upstream, feedback) -> switch (stage) {
            case IMPLEMENTATION -> new Engine.Output("implementation", Map.of("openapi.yaml", "wrong"));
            case DOCUMENTATION -> new Engine.Output("docs", Map.of("openapi.yaml", "openapi: 3.0.0"));
            default -> Engine.Output.text(stage.name());
        };
        Engine engine = new Engine(target, temp.resolve("run"), agent,
                (stage, artifact) -> new Engine.Reply("y", null), () -> {}, false);
        assertThrows(IllegalStateException.class, engine::run);
        assertFalse(Files.exists(target.resolve("openapi.yaml")));
    }
}
