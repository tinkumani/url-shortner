package com.agentic.orchestrator;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Instant;
import java.util.EnumMap;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;

public final class Model {
    private Model() {}

    public enum Stage { REQUIREMENTS, ARCHITECTURE, IMPLEMENTATION, TESTING, DOCUMENTATION, RELEASE_READINESS }
    public enum Status { PENDING, RUNNING, SUCCEEDED, FAILED }

    public record Decision(Stage stage, String actor, String decision, String hash, Instant at) {}

    public record RunState(Map<Stage, Status> statuses, Map<Stage, String> hashes,
                           List<Decision> decisions, boolean safeStop) {
        public RunState {
            statuses = Map.copyOf(statuses);
            hashes = Map.copyOf(hashes);
            decisions = List.copyOf(decisions);
        }

        public static RunState initial() {
            var statuses = new EnumMap<Stage, Status>(Stage.class);
            for (Stage stage : Stage.values()) statuses.put(stage, Status.PENDING);
            return new RunState(statuses, Map.of(), List.of(), false);
        }

        public RunState status(Stage stage, Status status) {
            var next = new EnumMap<Stage, Status>(statuses);
            next.put(stage, status);
            return new RunState(next, hashes, decisions, safeStop);
        }

        public RunState artifact(Stage stage, String hash) {
            var next = new EnumMap<Stage, String>(Stage.class);
            next.putAll(hashes);
            next.put(stage, hash);
            return new RunState(statuses, next, decisions, safeStop);
        }

        public RunState decision(Decision decision) {
            var next = new java.util.ArrayList<>(decisions);
            next.add(decision);
            return new RunState(statuses, hashes, next, safeStop);
        }

        public RunState stopped() {
            return new RunState(statuses, hashes, decisions, true);
        }
    }

    public static String sha256(String content) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                    .digest(content.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-256 unavailable", e);
        }
    }

    public static String jsonString(String value) {
        var out = new StringBuilder("\"");
        for (char c : value.toCharArray()) {
            switch (c) {
                case '"' -> out.append("\\\"");
                case '\\' -> out.append("\\\\");
                case '\n' -> out.append("\\n");
                case '\r' -> out.append("\\r");
                case '\t' -> out.append("\\t");
                default -> {
                    if (c < 0x20) out.append(String.format("\\u%04x", (int) c));
                    else out.append(c);
                }
            }
        }
        return out.append('"').toString();
    }

    public record AuditEvent(Instant timestamp, String runId, String correlationId,
                             String event, String actor, Stage stage, Map<String, String> details) {
        public AuditEvent {
            details = Map.copyOf(details);
        }
        public String toJson() {
            var fields = new java.util.LinkedHashMap<String, String>();
            fields.put("timestamp", timestamp.toString());
            fields.put("run_id", runId);
            fields.put("correlation_id", correlationId);
            fields.put("event", event);
            fields.put("actor", actor);
            if (stage != null) fields.put("stage", stage.name());
            fields.putAll(details);
            return fields.entrySet().stream()
                    .map(e -> jsonString(e.getKey()) + ":" + jsonString(e.getValue()))
                    .collect(java.util.stream.Collectors.joining(",", "{", "}"));
        }
    }
}
