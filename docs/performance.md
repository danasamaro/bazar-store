# Lab 2 - Performance results

Run tag: `default`. Requests per measurement: 300 info, 100 search, 50 buy. Client runs on the host, sequential requests, times in ms.

## Experiment 1 - response time without / with cache

| Request | No cache avg | No cache median | No cache p95 | Cache avg | Cache median | Cache p95 | Speed-up (avg) |
|---|---|---|---|---|---|---|---|
| info | 19.40 | 17.53 | 32.49 | 12.27 | 10.92 | 23.97 | 1.58x |
| search | 20.17 | 17.37 | 32.57 | 12.39 | 10.24 | 24.49 | 1.63x |
| buy | 105.35 | 100.38 | 129.65 | 111.82 | 102.01 | 143.83 | 0.94x |

Cache statistics for the run with caching on: hit ratio 0.938, 395 hits, 26 misses, 218 invalidations, 0 evictions (capacity 100).

## Experiment 2 - consistency and overhead

| Test | Result | Detail |
|---|---|---|
| T1 first read is a MISS, second read is a HIT | PASS | MISS then HIT |
| T2 after a purchase the cached entry was invalidated (MISS, fresh stock) | PASS | qty 9 -> 8, MISS |
| T3 both catalog replicas hold identical data after the purchase | PASS | replica1=8, replica2=8 |
| T4 price update sent to the backup is forwarded, replicated, and never served stale | PASS | price 50.0 -> 57.5 |
| T5 restock (new stock arrives) is visible immediately through the cache | PASS | qty 5 -> 8 |
| T6 20 concurrent purchases of a book with 5 copies: exactly 5 succeed, stock 0, replicas agree | PASS | 5 ok, 15 out-of-stock, stock 0/0 |
| T7 both order replicas logged the same set of orders | PASS | 111 orders in each file |

| Operation | Avg (ms) | Median (ms) | p95 (ms) |
|---|---|---|---|
| Read served from cache (hit) | 8.72 | 6.00 | 20.06 |
| Read after invalidation (miss, goes to a catalog replica) | 20.38 | 19.04 | 27.79 |
| Invalidate request (frontend cache push, 2 per write) | 6.08 | 5.91 | 6.35 |
| Replication to the backup replica | 26.49 | 26.66 | 30.31 |
| Whole update on the primary (invalidate + write + replicate) | 61.36 | 59.86 | 68.79 |

A cache miss costs about 11.66 ms more than a hit (2.3x).
