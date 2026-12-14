# Bazar.com Lab 2 - Replication, Caching and Consistency

Distributed Operating Systems, Fall 2026  
Author: Dana Samaro 
Repository: https://github.com/danasamaro/bazar-store

## 1. Overview

Lab 2 extends the Lab 1 book store (Flask microservices in Docker, REST/JSON) with **replication**, **caching** and **load balancing**. The system now has five containers: one front end (not replicated) and two replicas each of the catalog and order servers. Three books were added (ids 5-7).

```
Client -> Frontend :5000 (LRU cache + round-robin load balancer)
             |-> catalog1 :5001 (PRIMARY) <--sync--> catalog2 :5011 (BACKUP)
             |-> order1   :5002           <--sync--> order2   :5012
catalog1 --POST /invalidate/<id>--> Frontend   (server push)
```

## 2. How it works

**Front end.** The cache is integrated in the front-end process (internal function calls). It is a thread-safe **LRU** map (capacity 100) that stores the answers of `info` and `search`. Reads check the cache first; on a miss the request goes to a catalog replica and a successful answer is stored. Purchases are never cached. The **load balancer** is per-request **round-robin**, separately for the two catalog and the two order replicas; if the chosen replica is unreachable the next one is tried (fail-over). Responses carry `X-Cache` (HIT/MISS/BYPASS) and `X-Backend` (which replica answered), which the tests and the demo output use.

**Catalog replication (primary/backup).** Reads are served by either replica. All writes are executed by the **primary** (catalog1); a backup that receives an update forwards it to the primary. Under a write lock the primary (1) sends `POST /invalidate/<id>` to the front end *before* writing, (2) writes to its SQLite database, (3) synchronously pushes the new state (quantity, price) to the backup, and (4) invalidates again. Step 4 closes a race: between steps 1 and 3 a read served by the not-yet-updated backup could otherwise put a stale value back into the cache. Because there is a single writer, all replicas apply writes in the same order and stock can never go negative.

**Order replication.** A purchase is sent to one order replica, which reads the stock from a catalog replica, asks the catalog (primary) to decrement it, appends the order (unique `order_id`) to its `orders.csv` and pushes the record to the other order replica; the push is idempotent. If two buyers race for the last copy, the primary refuses the second decrement and that buyer receives HTTP 409 'out of stock'.

**Consistency guarantee.** A write invalidates the cached entry before the database changes and again after the backup has the new value, so a client never reads a cached value older than a completed write (tests T1-T6 below).

## 3. Experimental results

Setup: all five containers on one Windows host (Docker Desktop), one sequential client on the host, 300 info, 100 search and 50 buy requests per mode, times in milliseconds. Full data: `docs/performance.md`, `docs/performance.json`; plots: `docs/response_time.png`, `docs/consistency_overhead.png`.

| Request | No cache avg | With cache avg | Speed-up | No cache p95 | Cache p95 |
|---|---|---|---|---|---|
| info | 19.40 | 12.27 | 1.58x | 32.49 | 23.97 |
| search | 20.17 | 12.39 | 1.63x | 32.57 | 24.49 |
| buy | 105.35 | 111.82 | 0.94x | 129.65 | 143.83 |

With caching the hit ratio was 0.938 (395 hits, 26 misses, 218 invalidations, no evictions). Caching reduced the average read time by about 37% (info 19.4 to 12.3 ms, search 20.2 to 12.4 ms). Buy requests are writes and cannot use the cache; the 0.94x difference is within run-to-run noise (the catalog sends the same invalidations whether or not the cache is on).

| Operation | Avg | Median | p95 |
|---|---|---|---|
| Read served from cache (hit) | 8.72 | 6.00 | 20.06 |
| Read after invalidation (miss) | 20.38 | 19.04 | 27.79 |
| Invalidate request (push to front end) | 6.08 | 5.91 | 6.35 |
| Replication to the backup replica | 26.49 | 26.66 | 30.31 |
| Whole update on the primary | 61.36 | 59.86 | 68.79 |

**Cache miss cost:** a miss takes 20.4 ms against 8.7 ms for a hit (2.3x, about 11.7 ms extra), which is the extra hop front end to catalog plus the SQLite read. **Consistency overhead:** an update on the primary costs about 61 ms, of which 26 ms is synchronous replication and about 6 ms the invalidation push; this is paid only by writes, which are rare compared with reads. Because everything runs on one machine, a hit still costs about 9 ms (Docker port forwarding and the Flask development server dominate), so the absolute gain is modest; with a remote or slower catalog the gap would grow.

**Consistency tests** (all PASS): T1 miss then hit; T2 a purchase invalidates the entry and the next read shows the new stock; T3 both catalog replicas hold identical data; T4 a price update sent to the *backup* is forwarded, replicated and never served stale; T5 new stock is visible immediately; T6 20 concurrent purchases of a book with 5 copies give exactly 5 successes and stock 0 on both replicas; T7 both order replicas logged the same 111 orders.

## 4. Design tradeoffs

- **Cache inside the front end** (not a separate service): no extra network hop and simpler deployment; the cost is that the cache cannot be shared if the front end were ever replicated.
- **Primary/backup instead of multi-master:** one writer gives a single global write order, no oversell and no conflict resolution. The cost is that the primary is a bottleneck and a single point of failure for writes.
- **Synchronous replication and double invalidation:** strong consistency (no stale reads) at the price of a higher write latency (about 61 ms); asynchronous replication would be faster but could serve stale data.
- **Round-robin per request:** simple and balances evenly because requests have similar cost; least-loaded would need load information from the replicas.
- **Search results are cached too:** safe because they contain only id and title, which updates never change.
- **No in-process purchase lock any more:** with two order replicas a local lock would not help; correctness comes from the catalog primary, which serialises all stock changes.

## 5. Known limitations

- The primary catalog replica is a single point of failure for writes (no leader election); reads and fail-over between replicas still work.
- If the backup is down during a write it misses that update and there is no re-synchronisation on restart; if the front end is unreachable the invalidation is skipped with a warning and the write continues.
- No transaction across services: a crash after the stock decrement but before the order is logged leaves stock reduced without an order record.
- The cache is lost on restart; Flask development server; no authentication; the experiments use one machine and a sequential client, so they do not show behaviour under heavy parallel load.

## 6. Possible improvements

- Leader election (e.g. a Raft-style protocol) so a backup can become primary, and a catch-up log so a restarted replica re-synchronises.
- Asynchronous or quorum replication to cut write latency; a write-ahead log for orders to remove the cross-service gap.
- Time-to-live on cache entries as a safety net, a separate cache service (e.g. Redis) if the front end is replicated, and least-loaded balancing.
- gunicorn behind a reverse proxy, health checks in Compose, and a benchmark with parallel clients and a slower catalog (the catalog supports `SIMULATED_LATENCY_MS` for this).

## 7. How to run

```
git clone https://github.com/danasamaro/bazar-store.git
cd bazar-store
docker compose up --build -d      # 5 containers
python client_tests_lab2.py       # demo output -> docs/output_lab2.txt
pip install matplotlib
python perf_tests.py              # experiments -> docs/performance.md + plots
docker compose down               # stop (delete ./data to reset)
```

Ports: front end 5000, catalog 5001 (primary) and 5011 (backup), order 5002 and 5012. Cache controls: `POST /admin/cache/on|off|clear` and `GET /admin/stats` on the front end. The Lab 1 version is tagged `lab1-final`.
