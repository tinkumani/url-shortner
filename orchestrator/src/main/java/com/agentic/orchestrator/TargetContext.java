package com.agentic.orchestrator;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Pattern;

final class TargetContext {
    private static final int FILE_LIMIT = 16 * 1024, TOTAL_LIMIT = 64 * 1024;
    private static final String TOTAL_MARKERS = "[TRUNCATED_CONTEXT_BUDGET]\n[TRUNCATED: 64KB CONTEXT BUDGET REACHED]\n";
    private static final String FILE_MARKER = "\n[TRUNCATED: 16KB FILE LIMIT]\n";
    private static final Pattern ASSIGNMENT = Pattern.compile(
            "(?im)([\"']?\\b[A-Z0-9_]*(?:SECRET_KEY|API_KEY|PASSWORD)\\b[\"']?\\s*[:=]\\s*)[^\\r\\n]*");
    private static final Set<String> EXTENSIONS = Set.of(".java", ".py", ".xml", ".yml", ".yaml", ".properties", ".md", ".json");

    private TargetContext() {}

    static String render(Path root) throws IOException {
        List<Path> paths;
        try (var stream = Files.walk(root)) {
            paths = stream.filter(path -> !path.equals(root))
                    .filter(path -> eligible(root.relativize(path)))
                    .filter(path -> Files.isRegularFile(path, java.nio.file.LinkOption.NOFOLLOW_LINKS))
                    .sorted(Comparator.comparing(path -> root.relativize(path).toString().replace('\\', '/')))
                    .toList();
        }
        List<String> sections = new ArrayList<>();
        int contentBytes = 0;
        boolean totalTruncated = false;
        // Reserve room for the manifest and both budget markers before adding any section.
        int used = 128 + bytes(TOTAL_MARKERS);
        for (Path path : paths) {
            byte[] raw;
            try (var input = Files.newInputStream(path, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
                raw = input.readNBytes(FILE_LIMIT + 4);
            }
            boolean truncated = raw.length > FILE_LIMIT;
            int length = Math.min(raw.length, FILE_LIMIT);
            for (int i = 0; i < length; i++) if (raw[i] == 0) { length = -1; break; }
            if (length < 0) continue;
            String content = decodePrefix(raw, length, truncated);
            if (content == null) continue;
            if (truncated) {
                int lastLine = content.lastIndexOf('\n');
                content = lastLine < 0 ? "" : content.substring(0, lastLine);
            }
            content = ASSIGNMENT.matcher(content).replaceAll("$1[REDACTED]");
            if (truncated || bytes(content) > FILE_LIMIT) {
                content = utf8Prefix(content, FILE_LIMIT - bytes(FILE_MARKER)) + FILE_MARKER;
            }
            String section = "=== TARGET FILE: " + root.relativize(path).toString().replace('\\', '/')
                    + " ===\n" + content + "\n=== END FILE ===\n";
            if (used + bytes(section) > TOTAL_LIMIT) { totalTruncated = true; break; }
            sections.add(section);
            used += bytes(section);
            contentBytes += bytes(content);
        }
        StringBuilder result = new StringBuilder("Target context: included files=")
                .append(sections.size()).append(", bytes=").append(contentBytes).append('\n');
        sections.forEach(result::append);
        if (totalTruncated) result.append(TOTAL_MARKERS);
        return result.toString();
    }

    private static int bytes(String value) { return value.getBytes(StandardCharsets.UTF_8).length; }

    private static String utf8Prefix(String value, int limit) {
        byte[] raw = value.getBytes(StandardCharsets.UTF_8);
        if (raw.length <= limit) return value;
        return decodePrefix(raw, limit, true);
    }

    private static String decodePrefix(byte[] bytes, int length, boolean truncated) {
        for (int cut = 0; cut <= (truncated ? 3 : 0) && length - cut >= 0; cut++) {
            try {
                return StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes, 0, length - cut)).toString();
            } catch (CharacterCodingException ignored) { }
        }
        return null;
    }

    private static boolean eligible(Path relative) {
        for (Path part : relative) {
            String name = part.toString().toLowerCase(Locale.ROOT);
            if (name.equals(".git") || name.equals("target") || name.equals("__pycache__")
                    || name.equals(".venv") || name.equals("venv") || name.equals("node_modules")
                    || name.equals("build") || name.equals("dist") || name.equals(".pytest_cache")
                    || name.equals(".mypy_cache") || name.startsWith(".env")
                    || name.contains("secret") || name.contains("credential")
                    || name.endsWith(".key") || name.endsWith(".pem")) return false;
        }
        String name = relative.getFileName().toString().toLowerCase(Locale.ROOT);
        return EXTENSIONS.stream().anyMatch(name::endsWith);
    }
}
