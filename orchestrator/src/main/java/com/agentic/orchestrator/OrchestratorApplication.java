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
        Engine.Agent agent = "replay".equals(mode) ? replay(scenario) : live(scenario);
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
        };
        new Engine(target, run, agent, human, tests, "ambiguous".equals(scenario)).run();
        System.out.println("Run complete: " + run);
    }

    private static Map<String, String> parse(String[] args) {
        Map<String, String> options = new LinkedHashMap<>();
        for (int i = 0; i < args.length; i += 2) {
            if (i + 1 >= args.length || !java.util.Set.of("--scenario", "--mode", "--target", "--run-dir").contains(args[i]))
                throw new IllegalArgumentException("usage: --scenario greenfield|brownfield|ambiguous --mode replay|live [--target PATH] [--run-dir PATH]");
            options.put(args[i], args[i + 1]);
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
            case DOCUMENTATION -> Engine.Output.text("Describe service endpoints and operational safeguards.");
            case RELEASE_READINESS -> Engine.Output.text("Review generated changes and Maven test results before release.");
        };
    }

    private static Map<String, String> templates(boolean test, String scenario) throws IOException {
        Map<String, String> files = new LinkedHashMap<>();
        String main = "src/main/java/com/agentic/shortener/";
        if (!test) {
            for (String name : new String[] {"UrlShortenerApplication", "UrlMapping", "UrlMappingRepository"}) {
                files.put(main + name + ".java", resource(name + ".java.txt"));
            }
            for (String name : new String[] {"UrlShortenerService", "UrlShortenerController"}) {
                files.put(main + name + ".java", resource(scenario + "/" + name + ".java.txt"));
            }
            files.put("src/main/resources/application.properties", resource("application.properties.txt"));
        } else {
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

    private static Engine.Agent live(String scenario) {
        String executable = System.getenv("AGENTIC_LIVE_COMMAND");
        if (executable == null || executable.isBlank())
            throw new IllegalStateException("AGENTIC_LIVE_COMMAND is required for live mode");
        return (stage, upstream, feedback) -> {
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
            try (var input = process.outputWriter(StandardCharsets.UTF_8)) {
                input.write("Scenario: " + scenario + "\nStage: " + stage + "\nUpstream: " + upstream
                        + "\nFeedback: " + feedback
                        + "\nFor IMPLEMENTATION and TESTING emit file blocks: @@file relative/path"
                        + " on its own line, then full contents, then @@end on its own line."
                        + " For other stages emit plain text.\n");
            }
            if (!process.waitFor(120, TimeUnit.SECONDS)) {
                process.destroyForcibly();
                throw new IOException("live provider timed out");
            }
            if (process.exitValue() != 0) throw new IOException("live provider failed");
            String output = outputFuture.join();
            if (stage == Model.Stage.IMPLEMENTATION || stage == Model.Stage.TESTING) {
                Map<String, String> files = parseLiveFiles(output);
                return new Engine.Output("Live provider output for " + stage, files);
            }
            return Engine.Output.text(output);
        };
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
