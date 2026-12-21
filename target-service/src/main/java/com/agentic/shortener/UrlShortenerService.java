package com.agentic.shortener;

import jakarta.annotation.PreDestroy;
import java.net.*;
import java.security.SecureRandom;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.atomic.AtomicLong;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

@Service
public class UrlShortenerService {
    private static final Logger LOG = LoggerFactory.getLogger(UrlShortenerService.class);
    private static final String ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
    private final SecureRandom random = new SecureRandom();
    private final UrlMappingRepository repository;
    private final TransactionTemplate transactions;
    private final LinkedBlockingQueue<String> analytics = new LinkedBlockingQueue<>(1000);
    private final AtomicLong dropped = new AtomicLong();
    private final AtomicLong failed = new AtomicLong();
    private long loggedDropped;
    private final Set<String> blocked;

    public UrlShortenerService(UrlMappingRepository repository, TransactionTemplate transactions,
            @org.springframework.beans.factory.annotation.Value("${shortener.blocked-domains:}") String domains) {
        this.repository = repository;
        this.transactions = transactions;
        this.blocked = new HashSet<>();
        for (String domain : domains.split(",")) {
            if (!domain.isBlank()) blocked.add(domain.trim().toLowerCase(Locale.ROOT).replaceAll("\\.+$", ""));
        }
    }

    public void validate(String value) {
        if (value == null || value.length() > 2048) throw new IllegalArgumentException("invalid URL");
        try {
            URI uri = URI.create(value);
            if (!"https".equalsIgnoreCase(uri.getScheme()) || uri.getHost() == null || uri.getUserInfo() != null)
                throw new IllegalArgumentException("HTTPS URL required");
            String host = IDN.toASCII(uri.getHost()).toLowerCase(Locale.ROOT).replaceAll("\\.+$", "");
            if (host.equals("localhost") || host.endsWith(".localhost") || host.endsWith(".local"))
                throw new IllegalArgumentException("local destination");
            if (blocked.stream().anyMatch(d -> host.equals(d) || host.endsWith("." + d)))
                throw new IllegalArgumentException("blocked domain");
            InetAddress[] addresses = InetAddress.getAllByName(host);
            if (addresses.length == 0) throw new IllegalArgumentException("unresolved host");
            for (InetAddress address : addresses) {
                byte[] b = address.getAddress();
                boolean special4 = b.length == 4 && ((b[0] & 255) == 0 || (b[0] & 255) >= 224
                        || ((b[0] & 255) == 100 && (b[1] & 192) == 64)
                        || ((b[0] & 255) == 192 && (b[1] & 255) == 0)
                        || ((b[0] & 255) == 192 && (b[1] & 255) == 88 && (b[2] & 255) == 99)
                        || ((b[0] & 255) == 198 && ((b[1] & 254) == 18))
                        || ((b[0] & 255) == 198 && (b[1] & 255) == 51 && (b[2] & 255) == 100)
                        || ((b[0] & 255) == 203 && (b[1] & 255) == 0 && (b[2] & 255) == 113));
                boolean special6 = b.length == 16 && (((b[0] & 0xe0) != 0x20)
                        || ((b[0] & 255) == 0x20 && (b[1] & 255) == 0x02)
                        || ((b[0] & 255) == 0x20 && (b[1] & 255) == 0x01
                            && (b[2] & 255) == 0x0d && (b[3] & 255) == 0xb8));
                if (address.isAnyLocalAddress() || address.isLoopbackAddress() || address.isLinkLocalAddress()
                        || address.isSiteLocalAddress() || address.isMulticastAddress() || special4 || special6)
                    throw new IllegalArgumentException("non-public destination");
            }
        } catch (UnknownHostException | IllegalArgumentException ex) {
            throw new IllegalArgumentException("destination rejected", ex);
        }
    }

    public UrlMapping create(String url, Long ttlSeconds) {
        validate(url);
        if (ttlSeconds != null && (ttlSeconds < 1 || ttlSeconds > 30L * 24 * 3600))
            throw new IllegalArgumentException("TTL exceeds supported range");
        Instant now = Instant.now();
        for (int attempt = 0; attempt < 4; attempt++) {
            StringBuilder code = new StringBuilder();
            for (int i = 0; i < 8; i++) code.append(ALPHABET.charAt(random.nextInt(ALPHABET.length())));
            try {
                return repository.saveAndFlush(new UrlMapping(code.toString(), url, now,
                        ttlSeconds == null ? null : now.plusSeconds(ttlSeconds)));
            } catch (DataIntegrityViolationException ex) {
                if (attempt == 3) throw ex;
            }
        }
        throw new IllegalStateException("code generation failed");
    }

    public Optional<UrlMapping> find(String code) { return repository.findByShortCode(code); }
    public void recordClick(String code) { if (!analytics.offer(code)) dropped.incrementAndGet(); }
    public long pending() { return analytics.size(); }
    public long dropped() { return dropped.get(); }
    public long failed() { return failed.get(); }

    @Scheduled(fixedDelay = 1000)
    public synchronized void flush() {
        long lost = dropped.get();
        if (lost != loggedDropped) {
            LOG.warn("analytics_buffer_overflow dropped={}", lost);
            loggedDropped = lost;
        }
        List<String> batch = new ArrayList<>();
        analytics.drainTo(batch, 100);
        if (batch.isEmpty()) return;
        Map<String, Long> counts = new HashMap<>();
        batch.forEach(code -> counts.merge(code, 1L, Long::sum));
        try {
            transactions.executeWithoutResult(status -> counts.forEach(repository::addClicks));
        } catch (RuntimeException ex) {
            failed.incrementAndGet();
            LOG.error("analytics_flush_failed batch_size={}", batch.size(), ex);
        }
    }
    @PreDestroy public void close() {
        while (!analytics.isEmpty()) flush();
    }
}
