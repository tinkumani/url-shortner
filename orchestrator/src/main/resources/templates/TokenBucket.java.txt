package com.agentic.shortener;

import java.util.HashMap;
import java.util.Iterator;
import java.util.Map;
import java.util.function.LongSupplier;

final class TokenBucket {
    enum Result { ALLOWED, EXHAUSTED, FULL }
    private static final long NANOS_PER_SECOND = 1_000_000_000L;
    private final Map<String, Bucket> buckets = new HashMap<>();
    private final int maximumBuckets;
    private final LongSupplier clock;

    TokenBucket(int maximumBuckets, LongSupplier clock) {
        if (maximumBuckets < 1) throw new IllegalArgumentException("maximum buckets must be positive");
        this.maximumBuckets = maximumBuckets;
        this.clock = clock;
    }

    synchronized Result consume(String client, int capacity, int refillPerSecond) {
        long now = clock.getAsLong();
        Bucket bucket = buckets.get(client);
        if (bucket == null) {
            if (buckets.size() >= maximumBuckets) {
                Iterator<Bucket> iterator = buckets.values().iterator();
                while (iterator.hasNext()) {
                    Bucket candidate = iterator.next();
                    candidate.refill(now);
                    if (candidate.tokens >= candidate.capacity) iterator.remove();
                }
                if (buckets.size() >= maximumBuckets) return Result.FULL;
            }
            bucket = new Bucket(capacity, refillPerSecond, now);
            buckets.put(client, bucket);
        }
        bucket.refill(now);
        if (bucket.tokens < 1) return Result.EXHAUSTED;
        bucket.tokens--;
        return Result.ALLOWED;
    }

    private static final class Bucket {
        private final int capacity;
        private final int refillPerSecond;
        private double tokens;
        private long updated;

        Bucket(int capacity, int refillPerSecond, long now) {
            this.capacity = capacity;
            this.refillPerSecond = refillPerSecond;
            this.tokens = capacity;
            this.updated = now;
        }

        void refill(long now) {
            long elapsed = now - updated;
            if (elapsed > 0) {
                tokens = Math.min(capacity, tokens + (double) elapsed * refillPerSecond / NANOS_PER_SECOND);
                updated = now;
            }
        }
    }
}
