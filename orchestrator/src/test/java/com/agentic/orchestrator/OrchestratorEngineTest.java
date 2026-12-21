package com.agentic.orchestrator;

import static com.agentic.orchestrator.Model.Stage.*;
import static org.junit.jupiter.api.Assertions.*;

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
}
