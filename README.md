# Bazar.com - Multi-tier Online Book Store

Distributed and Operating Systems, Fall 2026
Author: Dana Samaro

Bazar.com is a tiny online book store built as Flask microservices that talk
over HTTP REST (JSON) and run in Docker containers.

- **Lab 1** (tag `lab1-final`): front end, catalog and order servers (3 containers).
- **Lab 2** (current `main`): replication, in-memory caching and load balancing (5 containers).

## Architecture (Lab 2)

```
Client -> Frontend :5000 (LRU cache + round-robin load balancer)
             |-> catalog1 :5001 (primary) <--sync--> catalog2 :5011 (backup)
             |-> order1   :5002           <--sync--> order2   :5012
catalog1 --POST /invalidate/<id>--> Frontend   (server push before/after every write)
```

| Service | Host port | Role | Storage |
|---------|-----------|------|---------|
| frontend | 5000 | Single entry point. In-memory LRU cache for info/search, round-robin load balancing, fail-over | none |
| catalog1 | 5001 | Primary replica: executes all writes, invalidates the cache, replicates to the backup | SQLite |
| catalog2 | 5011 | Backup replica: serves reads, forwards writes to the primary | SQLite |
| order1, order2 | 5002, 5012 | Purchase: check stock, decrement it, log the order, replicate the order to the peer | CSV |

Books: 1-4 from Lab 1 plus 5 *How to finish Project 3 on time*, 6 *Why theory classes are so hard*, 7 *Spring in the Pioneer Valley*.
Topics: `distributed systems`, `undergraduate school`, `spring break`.

## Requirements

Docker Desktop (with Compose), Python 3 (test scripts), git. `pip install matplotlib` for the plots.

## How to run

```bash
git clone https://github.com/danasamaro/bazar-store.git
cd bazar-store
docker compose up --build -d
docker compose ps            # 5 containers should be Up
```

Stop with `docker compose down`. To reset all data, stop and delete the `data/` folder.

## REST API (front end, port 5000)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/search/<topic>` | Books of a topic (`id`, `title`) |
| GET | `/info/<id>` | `title`, `quantity`, `price` |
| POST / PUT | `/purchase/<id>` | Buy one copy |
| POST | `/invalidate/<id>` | Internal: called by the catalog primary to drop a cache entry |
| POST | `/admin/cache/on`, `/off`, `/clear` | Enable, disable or clear the cache (experiments) |
| GET | `/admin/stats` | Cache hits, misses, invalidations, evictions |

Catalog replicas (ports 5001 and 5011): `GET /search/<topic>`, `GET /info/<id>`,
`PUT /update/<id>` with JSON such as `{"price": 55}` and/or `{"quantity_delta": 10}`
(a backup forwards the update to the primary), `POST /replicate/<id>` (internal).
Responses of the front end include the headers `X-Cache` (HIT/MISS/BYPASS) and `X-Backend`.

```bash
curl -i http://localhost:5000/info/1                  # first call: X-Cache: MISS
curl -i http://localhost:5000/info/1                  # second call: X-Cache: HIT
curl -X POST http://localhost:5000/purchase/1         # invalidates the cached entry
curl http://localhost:5000/search/spring%20break
curl http://localhost:5011/info/1                     # read straight from the backup replica
```

## Tests and experiments

```bash
python client_tests.py          # Lab 1 demo   -> docs/output.txt   (run on a fresh data folder)
python client_tests_lab2.py     # Lab 2 demo   -> docs/output_lab2.txt
python perf_tests.py            # Lab 2 experiments -> docs/performance.md, .json and plots
```

`perf_tests.py` measures average response time with and without the cache, runs
seven cache-consistency tests and measures the cost of invalidation, replication
and a cache miss. `--tag NAME` labels the output files of a run.

## Project structure

```
catalog/   catalog service (primary/backup replication, cache invalidation)
order/     order service (replicas, order replication)
frontend/  front end (LRU cache, load balancer)
docs/      design documents, outputs, performance results and plots
docker-compose.yml, client_tests.py, client_tests_lab2.py, perf_tests.py
```

## Documentation

- Lab 2 design document: `docs/design_lab2.pdf` / `docs/design_lab2.md`
- Lab 2 output: `docs/output_lab2.txt`; performance results: `docs/performance.md`
- Lab 1 design document: `docs/design.pdf` / `docs/design.md`; Lab 1 output: `docs/output.txt`
