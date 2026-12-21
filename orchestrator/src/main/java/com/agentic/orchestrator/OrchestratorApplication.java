package com.agentic.orchestrator;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Scanner;
import java.util.concurrent.TimeUnit;

public final class OrchestratorApplication {
    private OrchestratorApplication() {}

    public static void main(String[] args) throws Exception {
        Map<String, String> options = parse(args);
        String scenario = options.getOrDefault("--scenario", "greenfield");
        String mode = options.getOrDefault("--mode", "replay");
        if (!java.util.Set.of("greenfield", "brownfield", "ambiguous").contains(scenario))
            throw new IllegalArgumentException("unknown scenario");
        if (!java.util.Set.of("replay", "live").contains(mode)) throw new IllegalArgumentException("unknown mode");
        Path root = Path.of("").toAbsolutePath().normalize();
        Path target = Path.of(options.getOrDefault("--target", root.resolve("target-service").toString())).toAbsolutePath();
        Path run = Path.of(options.getOrDefault("--run-dir", root.resolve("orchestrator/run-java").toString()));
        if (!Files.isDirectory(target)) throw new IOException("target directory must exist");
        String approver = options.getOrDefault("--approver", System.getenv("USER"));
        if (approver == null || approver.isBlank()) throw new IllegalArgumentException("approver identity is required");
        boolean allowFallback = options.containsKey("--allow-fallback");
        String fallbackCommand = options.get("--fallback-command");
        if (allowFallback && !usableExecutable(fallbackCommand))
            throw new IllegalArgumentException("--allow-fallback requires a usable --fallback-command");
        if (!allowFallback && fallbackCommand != null)
            throw new IllegalArgumentException("--fallback-command requires --allow-fallback");
        Object targetLock = new Object();
        Engine.Agent agent = "replay".equals(mode) ? replay(scenario)
                : live(scenario, System.getenv("AGENTIC_LIVE_COMMAND"), target, targetLock);
        Engine.Agent fallback = allowFallback ? live(scenario, fallbackCommand, target, targetLock) : null;
        Scanner scanner = new Scanner(System.in, StandardCharsets.UTF_8);
        Engine.Human human = (stage, artifact) -> {
            System.out.printf("Review %s: %s%nApprove? [y/n/edit] ", stage, artifact);
            if (!scanner.hasNextLine()) throw new IOException("approval input closed");
            String decision = scanner.nextLine().trim();
            if (!"edit".equals(decision)) return new Engine.Reply(decision, null);
            System.out.println("Enter replacement, ending with a single dot:");
            StringBuilder replacement = new StringBuilder();
            while (scanner.hasNextLine()) {
                String line = scanner.nextLine();
                if (line.equals(".")) return new Engine.Reply("edit", replacement.toString());
                replacement.append(line).append('\n');
            }
            throw new IOException("approval edit input closed");
        };
        Engine.TestRunner tests = () -> {
            clearReports(target);
            Path wrapper = root.resolve("mvnw");
            Process process = new ProcessBuilder(wrapper.toString(), "-B", "-f",
                    target.resolve("pom.xml").toString(), "-DfailIfNoTests=true", "test")
                    .directory(root.toFile()).inheritIO().start();
            if (!process.waitFor(5, TimeUnit.MINUTES)) {
                process.destroyForcibly();
                throw new IOException("target Maven tests timed out");
            }
            int exit = process.exitValue();
            if (exit != 0) throw new IOException("target Maven tests failed: " + exit);
            verifyReports(target);
        };
        new Engine(target, run, agent, fallback, human, tests, "ambiguous".equals(scenario),
                approver, options.get("--approval-note"), targetLock).run();
        System.out.println("Run complete: " + run);
    }

    private static Map<String, String> parse(String[] args) {
        Map<String, String> options = new LinkedHashMap<>();
        for (int i = 0; i < args.length; i++) {
            String option = args[i];
            if (options.containsKey(option)) throw new IllegalArgumentException("duplicate option: " + option);
            if (option.equals("--allow-fallback")) { options.put(option, "true"); continue; }
            if (i + 1 >= args.length || !java.util.Set.of("--scenario", "--mode", "--target", "--run-dir",
                    "--fallback-command", "--approver", "--approval-note").contains(option))
                throw new IllegalArgumentException("invalid command-line option: " + option);
            options.put(option, args[++i]);
        }
        return options;
    }

    private static Engine.Agent replay(String scenario) {
        return (stage, upstream, feedback) -> switch (stage) {
            case REQUIREMENTS -> Engine.Output.text(scenario.equals("ambiguous")
                    ? "[AMBIGUOUS] Clarify security, user needs and compatibility."
                    : "Build and verify a guarded Spring Boot URL shortener: " + scenario);
            case ARCHITECTURE -> Engine.Output.text("Spring Boot 3.3, JPA, H2, public destination validation, 302 redirects and bounded asynchronous analytics.");
            case IMPLEMENTATION -> new Engine.Output("Generate URL shortener application.", templates(false, scenario));
            case TESTING -> new Engine.Output("Generate integration tests and run the Maven test gate.", templates(true, scenario));
            case DOCUMENTATION -> new Engine.Output("Describe service endpoints and operational safeguards.",
                    Map.of("openapi.yaml", resource(scenario + "/openapi.yaml.txt")));
            case RELEASE_READINESS -> Engine.Output.text("Review generated changes and Maven test results before release.");
        };
    }

    private static Map<String, String> templates(boolean test, String scenario) throws IOException {
        Map<String, String> files = new LinkedHashMap<>();
        String main = "src/main/java/com/agentic/shortener/";
        if (!test) {
            for (String name : new String[] {"UrlShortenerApplication", "UrlMapping", "UrlMappingRepository",
                    "TokenBucket", "RateLimitFilter"}) {
                files.put(main + name + ".java", resource(name + ".java.txt"));
            }
            for (String name : new String[] {"UrlShortenerService", "UrlShortenerController"}) {
                files.put(main + name + ".java", resource(scenario + "/" + name + ".java.txt"));
            }
            files.put("src/main/resources/application.properties", resource("application.properties.txt"));
        } else {
            files.put("src/test/java/com/agentic/shortener/RateLimitTest.java", resource("RateLimitTest.java.txt"));
            files.put("src/test/java/com/agentic/shortener/UrlShortenerIntegrationTest.java",
                    resource("UrlShortenerIntegrationTest.java.txt"));
            if ("brownfield".equals(scenario) || "ambiguous".equals(scenario)) {
                files.put("src/test/java/com/agentic/shortener/BrownfieldBatchTest.java",
                        resource("BrownfieldBatchTest.java.txt"));
            }
            if ("ambiguous".equals(scenario)) {
                files.put("src/test/java/com/agentic/shortener/EnterpriseHardeningTest.java",
                        resource("EnterpriseHardeningTest.java.txt"));
            }
        }
        return files;
    }

    private static String resource(String name) throws IOException {
        try (var stream = OrchestratorApplication.class.getResourceAsStream("/templates/" + name)) {
            if (stream == null) throw new IOException("missing template: " + name);
            return new String(stream.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    static Engine.Agent live(String scenario, String executable, Path target, Object targetLock) {
        if (!usableExecutable(executable))
            throw new IllegalStateException("AGENTIC_LIVE_COMMAND is required for live mode");
        return (stage, upstream, feedback) -> {
            String context = "";
            if (stage != Model.Stage.RELEASE_READINESS) {
                synchronized (targetLock) { context = TargetContext.render(target); }
            }
            String prompt = "Scenario: " + scenario + "\nStage: " + stage + "\nUpstream: " + upstream
                    + "\nFeedback: " + feedback
                    + "\n" + context
                    + "\nFor IMPLEMENTATION, TESTING and DOCUMENTATION emit file blocks: @@file relative/path"
                    + " on its own line, then full contents, then @@end on its own line."
                    + " DOCUMENTATION may write only openapi.yaml. For other stages emit plain text.\n";
            Process process = new ProcessBuilder(executable, stage.name()).redirectError(ProcessBuilder.Redirect.INHERIT).start();
            var outputFuture = java.util.concurrent.CompletableFuture.supplyAsync(() -> {
                try {
                    byte[] data = process.getInputStream().readNBytes(2_000_001);
                    if (data.length > 2_000_000) throw new IOException("live output exceeds size limit");
                    return new String(data, StandardCharsets.UTF_8);
                } catch (IOException e) {
                    throw new java.util.concurrent.CompletionException(e);
                }
            });
            var inputFuture = java.util.concurrent.CompletableFuture.runAsync(() -> {
                try (var input = process.outputWriter(StandardCharsets.UTF_8)) { input.write(prompt); }
                catch (IOException e) { throw new java.util.concurrent.CompletionException(e); }
            });
            if (!process.waitFor(120, TimeUnit.SECONDS)) {
                process.destroyForcibly();
                process.waitFor();
                throw new IOException("live provider timed out");
            }
            if (process.exitValue() != 0) throw new IOException("live provider failed");
            inputFuture.join();
            String output = outputFuture.join();
            if (stage == Model.Stage.IMPLEMENTATION || stage == Model.Stage.TESTING
                    || stage == Model.Stage.DOCUMENTATION) {
                Map<String, String> files = parseLiveFiles(output);
                if (stage == Model.Stage.DOCUMENTATION
                        && (files.size() != 1 || !files.containsKey("openapi.yaml")))
                    throw new Guardrails.PolicyException("documentation must generate only openapi.yaml");
                return new Engine.Output("Live provider output for " + stage, files);
            }
            return Engine.Output.text(output);
        };
    }

    private static boolean usableExecutable(String command) {
        if (command == null || command.isBlank()) return false;
        Path path = Path.of(command);
        if (path.isAbsolute() || command.contains("/") || command.contains("\\"))
            return Files.isRegularFile(path) && Files.isExecutable(path);
        String search = System.getenv("PATH");
        if (search == null) return false;
        for (String entry : search.split(java.io.File.pathSeparator)) {
            Path candidate = Path.of(entry.isEmpty() ? "." : entry).resolve(command);
            if (Files.isRegularFile(candidate) && Files.isExecutable(candidate)) return true;
        }
        return false;
    }

    private static java.util.List<Path> reportDirectories(Path target) throws IOException {
        try (var stream = Files.walk(target)) {
            return stream.filter(path -> path.getFileName() != null
                    && path.getFileName().toString().equals("surefire-reports")
                    && path.getParent() != null && path.getParent().getFileName().toString().equals("target"))
                    .toList();
        }
    }

    static void clearReports(Path target) throws IOException {
        for (Path path : reportDirectories(target)) {
            if (Files.isSymbolicLink(path)) throw new IOException("symlink in test reports");
            Guardrails.deleteTree(path);
        }
    }

    static void verifyReports(Path target) throws Exception {
        long executed = 0;
        var factory = javax.xml.parsers.DocumentBuilderFactory.newInstance();
        factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
        factory.setFeature("http://xml.org/sax/features/external-general-entities", false);
        factory.setFeature("http://xml.org/sax/features/external-parameter-entities", false);
        factory.setXIncludeAware(false);
        factory.setExpandEntityReferences(false);
        for (Path directory : reportDirectories(target)) {
            if (Files.isSymbolicLink(directory) || !Files.isDirectory(directory))
                throw new IOException("unsafe test report directory");
            try (var reports = Files.list(directory)) {
                for (Path report : reports.filter(p -> p.getFileName().toString().startsWith("TEST-")
                        && p.getFileName().toString().endsWith(".xml")).toList()) {
                    if (Files.isSymbolicLink(report) || !Files.isRegularFile(report))
                        throw new IOException("unsafe test report");
                    var root = factory.newDocumentBuilder().parse(report.toFile()).getDocumentElement();
                    if (!root.getTagName().equals("testsuite")) throw new IOException("invalid test report");
                    int tests = Integer.parseInt(root.getAttribute("tests"));
                    int skipped = Integer.parseInt(root.getAttribute("skipped"));
                    int failures = Integer.parseInt(root.getAttribute("failures"));
                    int errors = Integer.parseInt(root.getAttribute("errors"));
                    if (tests < 0 || skipped < 0 || skipped > tests || failures < 0 || errors < 0
                            || failures > 0 || errors > 0) throw new IOException("failed or invalid test report");
                    executed += tests - skipped;
                }
            }
        }
        if (executed == 0) throw new IOException("no target tests executed");
    }

    private static Map<String, String> parseLiveFiles(String output) throws IOException {
        Map<String, String> files = new LinkedHashMap<>();
        String path = null;
        StringBuilder content = new StringBuilder();
        for (String line : output.split("\n", -1)) {
            if (path == null) {
                if (line.isBlank()) continue;
                if (!line.startsWith("@@file ")) throw new IOException("expected live file header");
                path = line.substring(7).trim();
                if (path.isEmpty() || files.containsKey(path)) throw new IOException("invalid live file path");
                content.setLength(0);
            } else if (line.equals("@@end")) {
                files.put(path, content.toString());
                path = null;
            } else {
                content.append(line).append('\n');
            }
        }
        if (path != null || files.isEmpty()) throw new IOException("incomplete or empty live file output");
        return files;
    }
}
