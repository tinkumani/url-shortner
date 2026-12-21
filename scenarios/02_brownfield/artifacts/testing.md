# Brownfield testing

The implementation artifact contains the complete preserved and expanded
test suite. Run it after application from the target directory using:

    python3 -m unittest discover -s tests -v

Coverage includes mixed batch outcomes, ordering, limits and large bodies,
transaction rollback, URL policy, flush threshold and interval, explicit and
shutdown flush, overflow, write failure, non-blocking redirects and all prior
single-create, redirect, expiry, statistics, rate-limit and health tests.

The replay testing node records this text; it does not execute tests. The
operator must run and inspect them before release approval. Local performance
measurements used loopback HTTP and mocked destination DNS: 250 samples each
for cache hits and misses, 400 enqueue samples, and 100 batches of 50 items in
five waves of 20 concurrent requests. Results and environment are reported
here as observations, not guarantees for other hardware or real DNS. On this
macOS Python 3.13.2 host, two runs measured batch p95 at 82.770 and 74.757 ms;
redirect hit p95/p99 at 0.311/0.492 and 0.315/0.627 ms; miss p95/p99 at
1.942/2.247 and 1.956/2.490 ms; and enqueue p99 at 0.002 ms in both runs.
Baseline hit p95/p99 was 0.353/0.678 and 0.393/0.728 ms, and baseline miss
p95/p99 was 2.025/4.900 and 2.909/10.924 ms. These measurements do not prove
zero regression under other workloads, and destination DNS was not measured.
