"""
Lab 2 experiments for Bazar.com. Run with the 5 containers up:

    python perf_tests.py            # (optional: --tag slowdisk  to label the run)

Experiment 1: average response time for info / search / buy, WITHOUT and WITH cache.
Experiment 2: cache-consistency tests (PASS/FAIL), overhead of the consistency
              operations (invalidate + replicate) and latency of a cache miss.
Outputs (in docs/): performance[_tag].md, performance[_tag].json, *.png (needs matplotlib)
"""
import argparse
import csv
import http.client
import json
import os
import random
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ap = argparse.ArgumentParser()
ap.add_argument("--tag", default="", help="label added to output file names")
ap.add_argument("--n-info", type=int, default=300)
ap.add_argument("--n-search", type=int, default=100)
ap.add_argument("--n-buy", type=int, default=50)
ap.add_argument("--data-dir", default="data", help="folder with order1/ and order2/ (host volumes)")
args = ap.parse_args()

FRONT, CAT1, CAT2 = 5000, 5001, 5011      # host ports
DOCS = "docs"
SUF = f"_{args.tag}" if args.tag else ""
random.seed(42)
out_lines = []


def say(s=""):
    print(s)
    out_lines.append(s)


def req(port, method, path, body=None):
    """-> (status, json, headers, elapsed_ms)"""
    conn = http.client.HTTPConnection("localhost", port, timeout=20)
    data = json.dumps(body) if body is not None else None
    hdrs = {"Content-Type": "application/json"} if body is not None else {}
    t0 = time.perf_counter()
    conn.request(method, path, data, hdrs)
    r = conn.getresponse()
    raw = r.read()
    ms = (time.perf_counter() - t0) * 1000
    h = {k.lower(): v for k, v in r.getheaders()}
    conn.close()
    try:
        js = json.loads(raw)
    except ValueError:
        js = None
    return r.status, js, h, ms


def summary(xs):
    xs = sorted(xs)
    return {"n": len(xs), "avg": statistics.mean(xs), "median": statistics.median(xs),
            "p95": xs[int(0.95 * (len(xs) - 1))], "min": xs[0], "max": xs[-1]}


def fmt(s):
    return f"{s['avg']:.2f} | {s['median']:.2f} | {s['p95']:.2f}"


# ------------------------------------------------------------------ setup
try:
    req(FRONT, "GET", "/admin/stats")
except OSError:
    sys.exit("Cannot reach the frontend on localhost:5000 - run 'docker compose up --build -d' first.")

# make sure there is plenty of stock for the buy test
for item in (5, 7):
    _, cur, _, _ = req(CAT1, "GET", f"/info/{item}")
    if cur["quantity"] < 200:
        req(CAT1, "PUT", f"/update/{item}", {"quantity_delta": 200 - cur["quantity"]})

results = {"exp1": {}, "exp2": {}, "consistency": []}
TOPICS = ["distributed systems", "undergraduate school", "spring break"]

# ------------------------------------------------------------------ experiment 1
say("=" * 70)
say("EXPERIMENT 1 - average response time, without vs with cache")
say("=" * 70)
for mode in ("off", "on"):
    req(FRONT, "POST", "/admin/cache/clear")
    req(FRONT, "POST", f"/admin/cache/{mode}")
    ids = [random.randint(1, 7) for _ in range(args.n_info)]
    t_info = [req(FRONT, "GET", f"/info/{i}")[3] for i in ids]
    t_search = [req(FRONT, "GET", "/search/" + random.choice(TOPICS).replace(" ", "%20"))[3]
                for _ in range(args.n_search)]
    t_buy = []
    for k in range(args.n_buy):
        st, _, _, ms = req(FRONT, "POST", f"/purchase/{5 if k % 2 == 0 else 7}")
        if st == 200:
            t_buy.append(ms)
    stats = req(FRONT, "GET", "/admin/stats")[1]
    results["exp1"][mode] = {"info": summary(t_info), "search": summary(t_search),
                             "buy": summary(t_buy), "cache_stats": stats}
    say(f"cache {mode.upper():3}: info avg {results['exp1'][mode]['info']['avg']:.2f} ms, "
        f"search avg {results['exp1'][mode]['search']['avg']:.2f} ms, "
        f"buy avg {results['exp1'][mode]['buy']['avg']:.2f} ms, hit ratio {stats['hit_ratio']}")
req(FRONT, "POST", "/admin/cache/on")

# ------------------------------------------------------------------ experiment 2a: consistency
say("")
say("=" * 70)
say("EXPERIMENT 2a - cache consistency tests")
say("=" * 70)


def check(name, ok, detail=""):
    results["consistency"].append({"test": name, "pass": bool(ok), "detail": detail})
    say(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


req(FRONT, "POST", "/admin/cache/clear")
_, orig, _, _ = req(CAT1, "GET", "/info/1")
orig_price = orig["price"]

s, b1, h1, _ = req(FRONT, "GET", "/info/1")
s, b2, h2, _ = req(FRONT, "GET", "/info/1")
check("T1 first read is a MISS, second read is a HIT",
      h1["x-cache"] == "MISS" and h2["x-cache"] == "HIT", f"{h1['x-cache']} then {h2['x-cache']}")

q_before = b2["quantity"]
st, _, _, _ = req(FRONT, "POST", "/purchase/1")
s, b3, h3, _ = req(FRONT, "GET", "/info/1")
check("T2 after a purchase the cached entry was invalidated (MISS, fresh stock)",
      st == 200 and h3["x-cache"] == "MISS" and b3["quantity"] == q_before - 1,
      f"qty {q_before} -> {b3['quantity']}, {h3['x-cache']}")

_, c1, _, _ = req(CAT1, "GET", "/info/1")
_, c2, _, _ = req(CAT2, "GET", "/info/1")
check("T3 both catalog replicas hold identical data after the purchase",
      c1 == c2 == b3, f"replica1={c1['quantity']}, replica2={c2['quantity']}")

req(FRONT, "GET", "/info/1")                                    # cached again
new_price = orig_price + 7.5
st, _, _, _ = req(CAT2, "PUT", "/update/1", {"price": new_price})   # write sent to the BACKUP
s, b4, h4, _ = req(FRONT, "GET", "/info/1")
_, c1, _, _ = req(CAT1, "GET", "/info/1")
_, c2, _, _ = req(CAT2, "GET", "/info/1")
check("T4 price update sent to the backup is forwarded, replicated, and never served stale",
      st == 200 and b4["price"] == new_price and h4["x-cache"] == "MISS" and c1 == c2,
      f"price {orig_price} -> {b4['price']}")
req(CAT1, "PUT", "/update/1", {"price": orig_price})            # restore

req(FRONT, "GET", "/info/2")
_, before, _, _ = req(FRONT, "GET", "/info/2")
req(CAT1, "PUT", "/update/2", {"quantity_delta": 3})
_, after, h5, _ = req(FRONT, "GET", "/info/2")
check("T5 restock (new stock arrives) is visible immediately through the cache",
      after["quantity"] == before["quantity"] + 3 and h5["x-cache"] == "MISS",
      f"qty {before['quantity']} -> {after['quantity']}")

# T6 concurrent purchases must never oversell, replicas must agree
_, cur, _, _ = req(CAT1, "GET", "/info/6")
req(CAT1, "PUT", "/update/6", {"quantity_delta": 5 - cur["quantity"]})   # exactly 5 copies
with ThreadPoolExecutor(max_workers=20) as ex:
    codes = list(ex.map(lambda _: req(FRONT, "POST", "/purchase/6")[0], range(20)))
_, c1, _, _ = req(CAT1, "GET", "/info/6")
_, c2, _, _ = req(CAT2, "GET", "/info/6")
check("T6 20 concurrent purchases of a book with 5 copies: exactly 5 succeed, stock 0, replicas agree",
      codes.count(200) == 5 and codes.count(409) == 15 and c1["quantity"] == c2["quantity"] == 0,
      f"{codes.count(200)} ok, {codes.count(409)} out-of-stock, stock {c1['quantity']}/{c2['quantity']}")

# T7 order replicas hold the same orders (reads the volume files on the host)
f1 = os.path.join(args.data_dir, "order1", "orders.csv")
f2 = os.path.join(args.data_dir, "order2", "orders.csv")
if os.path.exists(f1) and os.path.exists(f2):
    ids = lambda p: {r[0] for r in csv.reader(open(p, newline="", encoding="utf-8"))} - {"order_id"}
    a, b = ids(f1), ids(f2)
    check("T7 both order replicas logged the same set of orders", a == b and len(a) > 0,
          f"{len(a)} orders in each file")
else:
    say(f"[SKIP] T7 order logs not found under '{args.data_dir}/' (run from the repo root)")

# ------------------------------------------------------------------ experiment 2b: overhead
say("")
say("=" * 70)
say("EXPERIMENT 2b - cost of consistency operations and of a cache miss")
say("=" * 70)
req(FRONT, "POST", "/admin/cache/on")
hit, miss, inv, rep, tot = [], [], [], [], []
for _ in range(30):
    req(FRONT, "GET", "/info/2")                                  # make sure it is cached
    hit.append(req(FRONT, "GET", "/info/2")[3])                   # cache HIT
    s, js, _, _ = req(CAT1, "PUT", "/update/2", {"quantity_delta": 1})   # triggers invalidate+replicate
    inv.append(js["timing_ms"]["invalidate"]); rep.append(js["timing_ms"]["replicate"])
    tot.append(js["timing_ms"]["total"])
    miss.append(req(FRONT, "GET", "/info/2")[3])                  # first read after invalidation = MISS
results["exp2"] = {"hit": summary(hit), "miss": summary(miss), "invalidate": summary(inv),
                   "replicate": summary(rep), "update_total": summary(tot)}
for k, v in results["exp2"].items():
    say(f"{k:13}: avg {v['avg']:.2f} ms  (median {v['median']:.2f}, p95 {v['p95']:.2f})")

# ------------------------------------------------------------------ report
e1, e2 = results["exp1"], results["exp2"]
md = ["# Lab 2 - Performance results", "",
      f"Run tag: `{args.tag or 'default'}`. Requests per measurement: {args.n_info} info, "
      f"{args.n_search} search, {args.n_buy} buy. Client runs on the host, sequential requests, times in ms.", "",
      "## Experiment 1 - response time without / with cache", "",
      "| Request | No cache avg | No cache median | No cache p95 | Cache avg | Cache median | Cache p95 | Speed-up (avg) |",
      "|---|---|---|---|---|---|---|---|"]
for k in ("info", "search", "buy"):
    a, c = e1["off"][k], e1["on"][k]
    md.append(f"| {k} | {a['avg']:.2f} | {a['median']:.2f} | {a['p95']:.2f} | "
              f"{c['avg']:.2f} | {c['median']:.2f} | {c['p95']:.2f} | {a['avg'] / c['avg']:.2f}x |")
st = e1["on"]["cache_stats"]
md += ["", f"Cache statistics for the run with caching on: hit ratio {st['hit_ratio']}, "
           f"{st['hits']} hits, {st['misses']} misses, {st['invalidations']} invalidations, "
           f"{st['evictions']} evictions (capacity {st['capacity']}).", "",
       "## Experiment 2 - consistency and overhead", "", "| Test | Result | Detail |", "|---|---|---|"]
for c in results["consistency"]:
    md.append(f"| {c['test']} | {'PASS' if c['pass'] else 'FAIL'} | {c['detail']} |")
md += ["", "| Operation | Avg (ms) | Median (ms) | p95 (ms) |", "|---|---|---|---|"]
for name, key in (("Read served from cache (hit)", "hit"),
                  ("Read after invalidation (miss, goes to a catalog replica)", "miss"),
                  ("Invalidate request (frontend cache push, 2 per write)", "invalidate"),
                  ("Replication to the backup replica", "replicate"),
                  ("Whole update on the primary (invalidate + write + replicate)", "update_total")):
    v = e2[key]
    md.append(f"| {name} | {v['avg']:.2f} | {v['median']:.2f} | {v['p95']:.2f} |")
md += ["", f"A cache miss costs about {e2['miss']['avg'] - e2['hit']['avg']:.2f} ms more than a hit "
           f"({e2['miss']['avg'] / e2['hit']['avg']:.1f}x)."]

os.makedirs(DOCS, exist_ok=True)
with open(f"{DOCS}/performance{SUF}.md", "w", encoding="utf-8") as f:
    f.write("\n".join(md) + "\n")
with open(f"{DOCS}/performance{SUF}.json", "w", encoding="utf-8") as f:
    json.dump(results, f, indent=2)

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(6, 3.8))
    labels = ["info", "search", "buy"]
    x = range(len(labels))
    ax.bar([i - 0.2 for i in x], [e1["off"][k]["avg"] for k in labels], 0.4, label="no cache")
    ax.bar([i + 0.2 for i in x], [e1["on"][k]["avg"] for k in labels], 0.4, label="with cache")
    ax.set_xticks(list(x)); ax.set_xticklabels(labels); ax.set_ylabel("avg response time (ms)")
    ax.set_title("Response time without vs with cache"); ax.legend(); fig.tight_layout()
    fig.savefig(f"{DOCS}/response_time{SUF}.png", dpi=150); plt.close(fig)

    fig, ax = plt.subplots(figsize=(7, 3.8))
    names = ["cache hit", "cache miss", "invalidate", "replicate", "whole update"]
    keys = ["hit", "miss", "invalidate", "replicate", "update_total"]
    ax.bar(names, [e2[k]["avg"] for k in keys], color=["#4c9", "#e84", "#58c", "#58c", "#888"])
    ax.set_ylabel("avg time (ms)"); ax.set_title("Cost of cache consistency operations")
    fig.tight_layout(); fig.savefig(f"{DOCS}/consistency_overhead{SUF}.png", dpi=150); plt.close(fig)
    say("\nPlots saved: response_time, consistency_overhead")
except ImportError:
    say("\n(matplotlib not installed: 'pip install matplotlib' to also get the plots)")

say(f"Saved docs/performance{SUF}.md and docs/performance{SUF}.json")
failed = [c for c in results["consistency"] if not c["pass"]]
say("ALL CONSISTENCY TESTS PASSED" if not failed else f"{len(failed)} CONSISTENCY TEST(S) FAILED")
