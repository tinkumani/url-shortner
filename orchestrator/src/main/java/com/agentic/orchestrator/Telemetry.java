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
import java.util.LinkedHashMap;

public final class Telemetry {
    private final Path directory;
    private final String runId = UUID.randomUUID().toString();
    private final String correlationId = UUID.randomUUID().toString();
    private int started, firstPass, retries, rollbacks, recoveries, fallbacks;
    private double recoverySeconds, aiSeconds, humanSeconds;
    private String previousHash = "0".repeat(64);

    public Telemetry(Path directory) throws IOException {
        this.directory = directory;
        Files.createDirectories(directory);
        Files.createFile(directory.resolve("audit_trace.jsonl"));
    }

    public synchronized void audit(String event, String actor, Model.Stage stage, Map<String, String> details) throws IOException {
        var fields = new LinkedHashMap<>(details);
        fields.put("prev_hash", previousHash);
        var entry = new Model.AuditEvent(Instant.now(), runId, correlationId, event, actor, stage, fields);
        String line = entry.toJson() + "\n";
        Files.writeString(directory.resolve("audit_trace.jsonl"), line,
                StandardCharsets.UTF_8, StandardOpenOption.APPEND);
        previousHash = Model.sha256(line);
    }
    public synchronized void started() { started++; }
    public synchronized void firstPass() { firstPass++; }
    public synchronized void retry() { retries++; }
    public synchronized void fallback() { fallbacks++; }
    public synchronized int fallbackCount() { return fallbacks; }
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
                + ",\"fallback_count\":" + fallbacks
                + ",\"rollback_count\":" + rollbacks
                + ",\"mttr_seconds\":" + (mttr() == null ? "null" : mttr())
                + ",\"ai_latency_seconds\":" + aiSeconds + ",\"human_latency_seconds\":" + humanSeconds + "}\n";
        Path staged = directory.resolve("metrics.json.tmp");
        Files.writeString(staged, text, StandardCharsets.UTF_8);
        Files.move(staged, directory.resolve("metrics.json"), StandardCopyOption.REPLACE_EXISTING);
    }

    public record Verification(String status, int line, String message) {}

    public static Verification verify(Path path) throws IOException {
        byte[] bytes = Files.readAllBytes(path);
        String text;
        try {
            text = StandardCharsets.UTF_8.newDecoder().decode(java.nio.ByteBuffer.wrap(bytes)).toString();
        } catch (java.nio.charset.CharacterCodingException e) {
            return new Verification("malformed", 0, "invalid UTF-8");
        }
        String previous = "0".repeat(64);
        int lineNumber = 0;
        boolean legacy = false;
        boolean chained = false;
        int start = 0;
        while (start < text.length()) {
            lineNumber++;
            int end = text.indexOf('\n', start);
            if (end < 0) return new Verification("malformed", lineNumber, "missing newline");
            String raw = text.substring(start, end + 1);
            Map<String, Object> object;
            try { object = new JsonParser(raw.substring(0, raw.length() - 1)).objectDocument(); }
            catch (IllegalArgumentException e) { return new Verification("malformed", lineNumber, e.getMessage()); }
            if (!object.containsKey("prev_hash")) {
                if (chained) return new Verification("malformed", lineNumber, "mixed chained and legacy records");
                legacy = true;
            } else {
                if (legacy) return new Verification("malformed", lineNumber, "mixed chained and legacy records");
                chained = true;
                Object value = object.get("prev_hash");
                if (!(value instanceof String hash) || !hash.matches("[0-9a-f]{64}"))
                    return new Verification("malformed", lineNumber, "invalid prev_hash");
                if (!hash.equals(previous)) return new Verification("mismatch", lineNumber, "prev_hash mismatch");
            }
            previous = Model.sha256(raw);
            start = end + 1;
        }
        if (lineNumber == 0) return new Verification("malformed", 0, "empty stream");
        return new Verification(legacy ? "legacy_unchained" : "valid", lineNumber, "");
    }

    private static final class JsonParser {
        private final String text;
        private int pos;
        JsonParser(String text) { this.text = text; }
        Map<String, Object> objectDocument() {
            Object value = value();
            whitespace();
            if (pos != text.length() || !(value instanceof Map<?, ?>)) throw bad();
            @SuppressWarnings("unchecked") Map<String, Object> result = (Map<String, Object>) value;
            return result;
        }
        private void whitespace() { while (pos < text.length() && " \t\r\n".indexOf(text.charAt(pos)) >= 0) pos++; }
        private IllegalArgumentException bad() { return new IllegalArgumentException("malformed JSON"); }
        private Object value() {
            whitespace();
            if (pos >= text.length()) throw bad();
            char c = text.charAt(pos);
            if (c == '"') return string();
            if (c == '{') {
                pos++;
                Map<String, Object> map = new LinkedHashMap<>();
                whitespace();
                if (take('}')) return map;
                do {
                    whitespace();
                    if (pos >= text.length() || text.charAt(pos) != '"') throw bad();
                    String key = string();
                    whitespace();
                    if (!take(':') || map.containsKey(key)) throw bad();
                    map.put(key, value());
                    whitespace();
                    if (take('}')) return map;
                } while (take(','));
                throw bad();
            }
            if (c == '[') {
                pos++; whitespace();
                if (take(']')) return java.util.List.of();
                do { value(); whitespace(); if (take(']')) return java.util.List.of(); } while (take(','));
                throw bad();
            }
            for (String literal : new String[] {"true", "false", "null"}) {
                if (text.startsWith(literal, pos)) { pos += literal.length(); return literal; }
            }
            var matcher = java.util.regex.Pattern.compile("-?(?:0|[1-9][0-9]*)(?:\\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
                    .matcher(text.substring(pos));
            if (!matcher.lookingAt()) throw bad();
            pos += matcher.end();
            return matcher.group();
        }
        private boolean take(char c) {
            if (pos < text.length() && text.charAt(pos) == c) { pos++; return true; }
            return false;
        }
        private String string() {
            if (!take('"')) throw bad();
            StringBuilder result = new StringBuilder();
            while (pos < text.length()) {
                char c = text.charAt(pos++);
                if (c == '"') return result.toString();
                if (c < 0x20) throw bad();
                if (c != '\\') { result.append(c); continue; }
                if (pos >= text.length()) throw bad();
                char escape = text.charAt(pos++);
                switch (escape) {
                    case '"', '\\', '/' -> result.append(escape);
                    case 'b' -> result.append('\b');
                    case 'f' -> result.append('\f');
                    case 'n' -> result.append('\n');
                    case 'r' -> result.append('\r');
                    case 't' -> result.append('\t');
                    case 'u' -> {
                        if (pos + 4 > text.length()) throw bad();
                        try { result.append((char) Integer.parseInt(text.substring(pos, pos + 4), 16)); }
                        catch (NumberFormatException e) { throw bad(); }
                        pos += 4;
                    }
                    default -> throw bad();
                }
            }
            throw bad();
        }
    }
}
