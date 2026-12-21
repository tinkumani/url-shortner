package com.agentic.shortener;

import java.io.IOException;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.util.UrlPathHelper;

@Component
public class RateLimitFilter extends OncePerRequestFilter {
    private final String standardKey;
    private final String enterpriseKey;
    private final TokenBucket buckets;

    public RateLimitFilter(@Value("${shortener.standard-api-key:}") String standardKey,
            @Value("${shortener.enterprise-api-key:}") String enterpriseKey,
            @Value("${shortener.rate-limit.max-buckets:10000}") int maximumBuckets) {
        this.standardKey = standardKey.trim();
        this.enterpriseKey = enterpriseKey.trim();
        this.buckets = new TokenBucket(maximumBuckets, System::nanoTime);
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        String path = UrlPathHelper.defaultInstance.getPathWithinApplication(request);
        boolean limited = ("POST".equals(request.getMethod())
                && (path.equals("/shorten") || path.equals("/shorten/batch")))
                || ("GET".equals(request.getMethod()) && path.matches("/stats/[^/]+"));
        if (!limited) {
            chain.doFilter(request, response);
            return;
        }
        String supplied = request.getHeader("X-API-Key");
        boolean enterprise = supplied != null && !enterpriseKey.isEmpty() && supplied.equals(enterpriseKey);
        boolean standard = supplied != null && !standardKey.isEmpty() && supplied.equals(standardKey);
        String client = enterprise || standard ? "key:" + supplied : "ip:" + request.getRemoteAddr();
        TokenBucket.Result result = buckets.consume(client, enterprise ? 150 : 30, enterprise ? 15 : 3);
        if (result == TokenBucket.Result.ALLOWED) {
            chain.doFilter(request, response);
            return;
        }
        response.setStatus(result == TokenBucket.Result.FULL ? 503 : 429);
        String requestId = request.getHeader("X-Request-ID");
        response.setHeader("X-Request-ID", requestId != null && requestId.matches("[A-Za-z0-9._~-]{1,128}")
                ? requestId : java.util.UUID.randomUUID().toString());
        response.setHeader("Cache-Control", "no-store");
        response.setContentType("application/json");
        response.getWriter().write(result == TokenBucket.Result.FULL
                ? "{\"error\":\"rate_limit_state_full\"}" : "{\"error\":\"rate_limit_exceeded\"}");
    }
}
