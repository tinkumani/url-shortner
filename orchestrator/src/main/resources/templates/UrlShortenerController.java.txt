package com.agentic.shortener;

import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

@RestController
public class UrlShortenerController {
    private final UrlShortenerService service;
    public UrlShortenerController(UrlShortenerService service) { this.service = service; }
    public record CreateRequest(String url, Long ttlSeconds) {}
    public record BatchRequest(List<CreateRequest> items) {}

    @PostMapping("/shorten")
    public ResponseEntity<?> shorten(@RequestBody CreateRequest request) {
        try {
            UrlMapping result = service.create(request.url(), request.ttlSeconds());
            return ResponseEntity.status(HttpStatus.CREATED).body(created(result));
        } catch (IllegalArgumentException ex) {
            return ResponseEntity.badRequest().body(Map.of("error", ex.getMessage()));
        }
    }

    @PostMapping("/shorten/batch")
    public ResponseEntity<?> batch(@RequestBody BatchRequest request) {
        if (request.items() == null || request.items().isEmpty() || request.items().size() > 50)
            return ResponseEntity.badRequest().body(Map.of("error", "items must contain 1 to 50 entries"));
        List<Map<String, Object>> results = new ArrayList<>();
        int succeeded = 0;
        for (int i = 0; i < request.items().size(); i++) {
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("index", i);
            CreateRequest item = request.items().get(i);
            try {
                if (item == null) throw new IllegalArgumentException("item required");
                result.putAll(created(service.create(item.url(), item.ttlSeconds())));
                result.put("ok", true);
                succeeded++;
            } catch (IllegalArgumentException ex) {
                result.put("ok", false);
                result.put("error", ex.getMessage());
            }
            results.add(result);
        }
        return ResponseEntity.ok(Map.of("results", results, "succeeded", succeeded,
                "failed", results.size() - succeeded));
    }

    @GetMapping("/{code:[A-Za-z0-9]+}")
    public ResponseEntity<?> redirect(@PathVariable("code") String code) {
        var found = service.find(code);
        if (found.isEmpty()) return ResponseEntity.notFound().build();
        UrlMapping mapping = found.get();
        if (mapping.getExpiresAt() != null && !mapping.getExpiresAt().isAfter(Instant.now()))
            return ResponseEntity.status(HttpStatus.GONE).body(Map.of("error", "expired"));
        try { service.validate(mapping.getTargetUrl()); }
        catch (IllegalArgumentException ex) {
            return ResponseEntity.status(HttpStatus.GONE).body(Map.of("error", "destination rejected"));
        }
        service.recordClick(code);
        return ResponseEntity.status(HttpStatus.FOUND).header(HttpHeaders.LOCATION, mapping.getTargetUrl())
                .header(HttpHeaders.CACHE_CONTROL, "no-store").build();
    }

    @GetMapping("/stats/{code}")
    public ResponseEntity<?> stats(@PathVariable("code") String code) {
        return service.find(code).<ResponseEntity<?>>map(mapping ->
                ResponseEntity.ok(Map.of("code", mapping.getShortCode(), "clickCount", mapping.getClickCount())))
                .orElseGet(() -> ResponseEntity.notFound().build());
    }

    @GetMapping("/health")
    public Map<String, Object> health(@RequestParam(name = "analytics", defaultValue = "false") boolean analytics) {
        if (!analytics) return Map.of("status", "ok");
        return Map.of("status", "ok", "bufferedPending", service.pending(),
                "droppedEvents", service.dropped(), "failedFlushes", service.failed());
    }

    private Map<String, Object> created(UrlMapping mapping) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("code", mapping.getShortCode());
        result.put("targetUrl", mapping.getTargetUrl());
        result.put("createdAt", mapping.getCreatedAt());
        result.put("expiresAt", mapping.getExpiresAt());
        return result;
    }
}
