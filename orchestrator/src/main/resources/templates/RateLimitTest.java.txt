package com.agentic.shortener;

import static org.junit.jupiter.api.Assertions.*;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicLong;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockFilterChain;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;

class RateLimitTest {
    @Test void refillsAndKeepsClientsSeparate() {
        AtomicLong clock = new AtomicLong();
        TokenBucket buckets = new TokenBucket(3, clock::get);
        for (int i = 0; i < 30; i++) assertEquals(TokenBucket.Result.ALLOWED, buckets.consume("ip:a", 30, 3));
        assertEquals(TokenBucket.Result.EXHAUSTED, buckets.consume("ip:a", 30, 3));
        assertEquals(TokenBucket.Result.ALLOWED, buckets.consume("ip:b", 30, 3));
        for (int i = 0; i < 150; i++) assertEquals(TokenBucket.Result.ALLOWED, buckets.consume("key:e", 150, 15));
        assertEquals(TokenBucket.Result.EXHAUSTED, buckets.consume("key:e", 150, 15));
        clock.addAndGet(1_000_000_000L);
        for (int i = 0; i < 3; i++) assertEquals(TokenBucket.Result.ALLOWED, buckets.consume("ip:a", 30, 3));
        assertEquals(TokenBucket.Result.EXHAUSTED, buckets.consume("ip:a", 30, 3));
        for (int i = 0; i < 15; i++) assertEquals(TokenBucket.Result.ALLOWED, buckets.consume("key:e", 150, 15));
        assertEquals(TokenBucket.Result.EXHAUSTED, buckets.consume("key:e", 150, 15));
    }

    @org.junit.jupiter.api.Nested
    @org.springframework.boot.test.context.SpringBootTest(properties = {
            "shortener.standard-api-key=integration-test-key",
            "shortener.require-api-key=false"
    })
    @org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc
    class RateLimitIntegrationTest {
        @org.springframework.beans.factory.annotation.Autowired
        org.springframework.test.web.servlet.MockMvc mvc;
        @org.springframework.beans.factory.annotation.Autowired
        UrlMappingRepository repository;

        @Test void registeredFilterLimitsProtectedEndpointsButNotPublicRoutes() throws Exception {
            repository.saveAndFlush(new UrlMapping("ratecheck", "https://8.8.8.8/",
                    java.time.Instant.now(), null));
            boolean rejected = false;
            for (int i = 0; i < 200 && !rejected; i++) {
                var result = mvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders
                        .get("/stats/missing").header("X-API-Key", "integration-test-key"))
                        .andReturn().getResponse();
                if (result.getStatus() == 429) {
                    assertEquals("{\"error\":\"rate_limit_exceeded\"}", result.getContentAsString());
                    rejected = true;
                } else {
                    assertEquals(404, result.getStatus());
                }
            }
            assertTrue(rejected, "configured client should eventually exhaust its bucket");
            mvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get("/health"))
                    .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers.status().isOk());
            mvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get("/ratecheck"))
                    .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers.status().isFound())
                    .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers.header()
                            .string("Location", "https://8.8.8.8/"));
        }
    }

    @Test void fullStateFailsClosedAndReclaimsOnlyRefilledBuckets() {
        AtomicLong clock = new AtomicLong();
        TokenBucket buckets = new TokenBucket(1, clock::get);
        assertEquals(TokenBucket.Result.ALLOWED, buckets.consume("a", 30, 3));
        assertEquals(TokenBucket.Result.FULL, buckets.consume("b", 30, 3));
        clock.addAndGet(1_000_000_000L);
        assertEquals(TokenBucket.Result.ALLOWED, buckets.consume("b", 30, 3));
    }

    @Test void concurrentRequestsCannotOverspend() throws Exception {
        TokenBucket buckets = new TokenBucket(10, () -> 0L);
        var executor = Executors.newFixedThreadPool(16);
        try {
            CountDownLatch start = new CountDownLatch(1);
            java.util.List<Future<TokenBucket.Result>> results = new java.util.ArrayList<>();
            for (int i = 0; i < 100; i++) results.add(executor.submit(() -> {
                start.await();
                return buckets.consume("same", 30, 3);
            }));
            start.countDown();
            int allowed = 0;
            for (Future<TokenBucket.Result> result : results)
                if (result.get() == TokenBucket.Result.ALLOWED) allowed++;
            assertEquals(30, allowed);
        } finally {
            executor.shutdownNow();
        }
    }

    @Test void filterUsesConfiguredKeysRemoteAddressAndProtectsOnlyRequestedEndpoints() throws Exception {
        RateLimitFilter filter = new RateLimitFilter("std-key-001", "ent-key-001", 100);
        for (int i = 0; i < 30; i++) {
            MockHttpServletResponse response = request(filter, i % 2 == 0 ? "POST" : "GET",
                    i % 2 == 0 ? "/shorten/batch" : "/stats/code", "std-key-001", "1.1.1.1", null);
            assertEquals(200, response.getStatus());
        }
        MockHttpServletResponse rejected = request(filter, "POST", "/shorten", "std-key-001", "2.2.2.2", null);
        assertEquals(429, rejected.getStatus());
        assertEquals("{\"error\":\"rate_limit_exceeded\"}", rejected.getContentAsString());
        assertEquals("trace-test", rejected.getHeader("X-Request-ID"));
        assertEquals("no-store", rejected.getHeader("Cache-Control"));
        assertEquals(200, request(filter, "POST", "/shorten", "ent-key-001", "1.1.1.1", null).getStatus());
        for (int i = 0; i < 30; i++)
            assertEquals(200, request(filter, "GET", "/stats/code", "invalid", "3.3.3.3", "4.4.4.4").getStatus());
        assertEquals(429, request(filter, "GET", "/stats/code", null, "3.3.3.3", "5.5.5.5").getStatus());
        assertEquals(200, request(filter, "GET", "/health", null, "3.3.3.3", null).getStatus());
        assertEquals(200, request(filter, "GET", "/abc", null, "3.3.3.3", null).getStatus());
        assertEquals(200, request(filter, "GET", "/stats/code", null, "4.4.4.4", null).getStatus());
    }

    @Test void servletPathNormalizationAndFullStateAreEnforced() throws Exception {
        RateLimitFilter filter = new RateLimitFilter("", "", 1);
        for (int i = 0; i < 30; i++)
            assertEquals(200, request(filter, "POST", "/shorten;extra=1", null, "a", null).getStatus());
        assertEquals(429, request(filter, "POST", "/shorten;extra=1", null, "a", null).getStatus());
        assertEquals(429, request(filter, "POST", "/%73horten", null, "a", null).getStatus());
        MockHttpServletResponse full = request(filter, "POST", "/shorten", null, "b", null);
        assertEquals(503, full.getStatus());
        assertEquals("{\"error\":\"rate_limit_state_full\"}", full.getContentAsString());
    }

    private MockHttpServletResponse request(RateLimitFilter filter, String method, String path,
            String key, String remote, String forwarded) throws Exception {
        MockHttpServletRequest request = new MockHttpServletRequest(method, path);
        request.setServletPath(path);
        request.setRemoteAddr(remote);
        request.addHeader("X-Request-ID", "trace-test");
        if (key != null) request.addHeader("X-API-Key", key);
        if (forwarded != null) request.addHeader("X-Forwarded-For", forwarded);
        MockHttpServletResponse response = new MockHttpServletResponse();
        filter.doFilter(request, response, new MockFilterChain());
        return response;
    }
}
