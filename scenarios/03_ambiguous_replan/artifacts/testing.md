# Enterprise testing

The implementation includes the original 19 tests plus enterprise tests for
authentication, public routes, optional invalid keys, independent tier buckets,
domain and subdomain blocking, redirect revalidation, SSRF, TTL and batch errors,
request IDs, structured logs and configuration failures. Run from the target:

    python3 -m unittest discover -s tests -v

This replay node does not execute tests. Review the results before release.
