package com.agentic.orchestrator;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;

public final class Telemetry {
    private final Path directory;
    private final String runId = UUID.randomUUID().toString();
    private final String correlationId = UUID.randomUUID().toString();
    private int started, firstPass, retries, rollbacks, recoveries;
    private double recoverySeconds, aiSeconds, humanSeconds;

    public Telemetry(Path directory) throws IOException {
        this.directory = directory;
        Files.createDirectories(directory);
    }

    public synchronized void audit(String event, String actor, Model.Stage stage, Map<String, String> details) throws IOException {
        var entry = new Model.AuditEvent(Instant.now(), runId, correlationId, event, actor, stage, details);
        Files.writeString(directory.resolve("audit_trace.jsonl"), entry.toJson() + "\n",
                StandardCharsets.UTF_8, StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    }
    public synchronized void started() { started++; }
    public synchronized void firstPass() { firstPass++; }
    public synchronized void retry() { retries++; }
    public synchronized void rollback() { rollbacks++; }
    public synchronized void recovered(double seconds) { recoverySeconds += seconds; recoveries++; }
    public synchronized void ai(double seconds) { aiSeconds += seconds; }
    public synchronized void human(double seconds) { humanSeconds += seconds; }
    public synchronized int retries() { return retries; }
    public synchronized int rollbacks() { return rollbacks; }
    public synchronized Double mttr() { return recoveries == 0 ? null : recoverySeconds / recoveries; }

    public synchronized void writeMetrics() throws IOException {
        String text = "{\"run_id\":" + Model.jsonString(runId)
                + ",\"correlation_id\":" + Model.jsonString(correlationId)
                + ",\"first_pass_yield\":" + (started == 0 ? 0.0 : (double) firstPass / started)
                + ",\"nodes_started\":" + started + ",\"retry_count\":" + retries
                + ",\"rollback_count\":" + rollbacks
                + ",\"mttr_seconds\":" + (mttr() == null ? "null" : mttr())
                + ",\"ai_latency_seconds\":" + aiSeconds + ",\"human_latency_seconds\":" + humanSeconds + "}\n";
        Path staged = directory.resolve("metrics.json.tmp");
        Files.writeString(staged, text, StandardCharsets.UTF_8);
        Files.move(staged, directory.resolve("metrics.json"), StandardCopyOption.REPLACE_EXISTING);
    }
}
