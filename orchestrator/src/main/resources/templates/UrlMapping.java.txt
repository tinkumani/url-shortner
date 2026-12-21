package com.agentic.shortener;

import jakarta.persistence.*;
import java.time.Instant;

@Entity
@Table(name = "url_mapping", indexes = @Index(name = "idx_short_code", columnList = "shortCode", unique = true))
public class UrlMapping {
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;
    @Column(nullable = false, unique = true, length = 32)
    private String shortCode;
    @Column(nullable = false, length = 2048)
    private String targetUrl;
    @Column(nullable = false)
    private Instant createdAt;
    private Instant expiresAt;
    @Column(nullable = false)
    private long clickCount;
    protected UrlMapping() {}
    public UrlMapping(String shortCode, String targetUrl, Instant createdAt, Instant expiresAt) {
        this.shortCode = shortCode;
        this.targetUrl = targetUrl;
        this.createdAt = createdAt;
        this.expiresAt = expiresAt;
    }
    public String getShortCode() { return shortCode; }
    public String getTargetUrl() { return targetUrl; }
    public Instant getCreatedAt() { return createdAt; }
    public Instant getExpiresAt() { return expiresAt; }
    public long getClickCount() { return clickCount; }
}
