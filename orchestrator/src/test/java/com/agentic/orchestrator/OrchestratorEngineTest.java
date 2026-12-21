package com.agentic.orchestrator;

import static com.agentic.orchestrator.Model.Stage.*;
import static org.junit.jupiter.api.Assertions.*;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;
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
