"""
Lab 2 demo client: shows load balancing, caching (HIT/MISS), invalidation and
replication through the front end, then saves everything (plus the logs of all
5 containers) to docs/output_lab2.txt.   Run with the containers up:
    python client_tests_lab2.py
"""
import http.client
import json
import subprocess
import urllib.parse

OUT = "docs/output_lab2.txt"
lines = []


def log(s=""):
    print(s)
    lines.append(s)


def call(port, method, path, label):
    c = http.client.HTTPConnection("localhost", port, timeout=15)
    c.request(method, path)
    r = c.getresponse()
    body = r.read().decode()
    hdr = {k.lower(): v for k, v in r.getheaders()}
    c.close()
    extra = ""
    if "x-cache" in hdr:
        extra = f"   [X-Cache: {hdr['x-cache']}, served by: {hdr['x-backend']}]"
    log(f"\n--- {label} ---")
    log(f"{method} :{port}{path} -> HTTP {r.status}{extra}")
    try:
        log(json.dumps(json.loads(body), indent=2))
    except ValueError:
        log(body)


F = 5000
log("===== PART 1: LOAD BALANCING (round-robin over 2 catalog replicas) =====")
call(F, "POST", "/admin/cache/off", "disable cache to see the load balancer alone")
for i in range(4):
    call(F, "GET", "/info/3", f"info 3, request {i + 1} (note the alternating replica)")
call(F, "POST", "/admin/cache/on", "enable cache again")
call(F, "POST", "/admin/cache/clear", "clear cache")

log("\n===== PART 2: CACHING (new books 5-7 included) =====")
call(F, "GET", "/search/" + urllib.parse.quote("spring break"), "search topic 'spring break' (miss)")
call(F, "GET", "/search/" + urllib.parse.quote("undergraduate school"), "search topic 'undergraduate school' (miss)")
call(F, "GET", "/info/5", "info 5 - first time: MISS")
call(F, "GET", "/info/5", "info 5 - second time: HIT (no backend call)")
call(F, "GET", "/admin/stats", "cache statistics")

log("\n===== PART 3: CONSISTENCY (invalidate on write) =====")
call(F, "POST", "/purchase/5", "purchase 5 (order replica 1 or 2)")
call(F, "GET", "/info/5", "info 5 after purchase: MISS (entry was invalidated) and stock decreased")
call(F, "GET", "/info/5", "info 5 again: HIT")
call(F, "POST", "/purchase/5", "purchase 5 again (other order replica)")
call(F, "GET", "/info/5", "info 5: MISS again, stock decreased again")

log("\n===== PART 4: REPLICATION =====")
conn = http.client.HTTPConnection("localhost", 5011, timeout=15)
conn.request("PUT", "/update/7", json.dumps({"quantity_delta": 5, "price": 28.0}),
             {"Content-Type": "application/json"})
r = conn.getresponse()
log("\n--- update 7 (+5 stock, price 28.0) sent to the BACKUP replica :5011 ---")
log(f"PUT :5011/update/7 -> HTTP {r.status}")
log(json.dumps(json.loads(r.read().decode()), indent=2))
conn.close()
call(5001, "GET", "/info/7", "catalog replica 1 (primary) directly")
call(5011, "GET", "/info/7", "catalog replica 2 (backup) directly: same data")
call(F, "GET", "/info/7", "through the front end: fresh value")

log("\n===== PART 5: OUT OF STOCK / NOT FOUND =====")
call(F, "POST", "/purchase/99", "purchase unknown book 99")
call(F, "GET", "/info/99", "info unknown book 99")

log("\n===== SERVER LOGS =====")
for svc in ["frontend", "catalog1", "catalog2", "order1", "order2"]:
    try:
        out = subprocess.run(["docker", "compose", "logs", "--no-color", "--no-log-prefix", svc],
                             capture_output=True, text=True, encoding="utf-8").stdout
    except OSError:
        out = "(docker not available)"
    log(f"\n----- {svc.upper()} LOG -----")
    log(out)

with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(lines))
print(f"\nSaved to {OUT}")
