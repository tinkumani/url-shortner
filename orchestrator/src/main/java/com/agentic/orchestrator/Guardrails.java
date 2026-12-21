package com.agentic.orchestrator;

import java.io.IOException;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.FileVisitResult;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.regex.Pattern;

public final class Guardrails {
    private static final Pattern SECRET = Pattern.compile(
            "(?i)\\b(?:api[_-]?key|password|secret|token)\\s*[:=]\\s*[\"'][^\"']{8,}[\"']");
    private static final Pattern PERMANENT_REDIRECT = Pattern.compile(
            "(?i)\\b(?:301|moved_permanently|permanent_redirect)\\b");
    private Guardrails() {}

    public static final class PolicyException extends RuntimeException {
        public PolicyException(String message) { super(message); }
    }

    public static void validateContent(String content) {
        if (content == null || content.isBlank()) throw new PolicyException("empty output");
        if (SECRET.matcher(content).find()) throw new PolicyException("hardcoded secret");
        if (content.contains("0.0.0.0/0")) throw new PolicyException("unrestricted network");
        if (PERMANENT_REDIRECT.matcher(content).find()) throw new PolicyException("permanent redirect");
    }

    public static Path safeDestination(Path root, String relative) throws IOException {
        Path base = root.toRealPath(LinkOption.NOFOLLOW_LINKS);
        Path part = Path.of(relative);
        if (Files.isSymbolicLink(root) || part.isAbsolute() || relative.isBlank()
                || !part.normalize().equals(part) || !base.resolve(part).normalize().startsWith(base)) {
            throw new PolicyException("path escapes target");
        }
        Path current = base;
        for (Path component : part) {
            current = current.resolve(component);
            if (Files.isSymbolicLink(current)) throw new PolicyException("symlink in target path");
        }
        return current;
    }

    private static void copyTree(Path source, Path destination) throws IOException {
        Files.walkFileTree(source, new SimpleFileVisitor<>() {
            @Override public FileVisitResult preVisitDirectory(Path dir, BasicFileAttributes attrs) throws IOException {
                if (Files.isSymbolicLink(dir)) throw new IOException("symlink in snapshot");
                Files.createDirectories(destination.resolve(source.relativize(dir)));
                return FileVisitResult.CONTINUE;
            }
            @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) throws IOException {
                if (!attrs.isRegularFile()) throw new IOException("non-regular file in snapshot");
                Files.copy(file, destination.resolve(source.relativize(file)), StandardCopyOption.COPY_ATTRIBUTES);
                return FileVisitResult.CONTINUE;
            }
        });
    }

    private static void atomicMove(Path source, Path target) throws IOException {
        try { Files.move(source, target, StandardCopyOption.ATOMIC_MOVE); }
        catch (AtomicMoveNotSupportedException e) { throw new IOException("atomic rename unavailable", e); }
    }

    public static Path snapshotDirectory(Path target) throws IOException {
        if (!Files.isDirectory(target, LinkOption.NOFOLLOW_LINKS) || Files.isSymbolicLink(target))
            throw new IOException("target must be a real directory");
        Path parent = target.toAbsolutePath().getParent();
        Path container = Files.createTempDirectory(parent, ".snapshot-");
        Path staged = container.resolve("staged");
        try {
            copyTree(target, staged);
            Path snapshot = container.resolve("snapshot");
            atomicMove(staged, snapshot);
            return snapshot;
        } catch (IOException e) {
            deleteTree(container);
            throw e;
        }
    }

    public static void restoreSnapshot(Path snapshot, Path target) throws IOException {
        Path container = snapshot.getParent();
        Path staged = container.resolve("restore");
        Path displaced = container.resolve("displaced");
        copyTree(snapshot, staged);
        atomicMove(target, displaced);
        try { atomicMove(staged, target); }
        catch (IOException e) { atomicMove(displaced, target); throw e; }
        deleteTree(displaced);
    }

    public static void deleteTree(Path path) throws IOException {
        if (!Files.exists(path, LinkOption.NOFOLLOW_LINKS)) return;
        Files.walkFileTree(path, new SimpleFileVisitor<>() {
            @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) throws IOException {
                Files.delete(file);
                return FileVisitResult.CONTINUE;
            }
            @Override public FileVisitResult postVisitDirectory(Path dir, IOException error) throws IOException {
                if (error != null) throw error;
                Files.delete(dir);
                return FileVisitResult.CONTINUE;
            }
        });
    }
}
