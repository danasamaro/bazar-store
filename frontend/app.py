"""
Front-end microservice (Lab 2): in-memory cache + load balancer.
The front end is NOT replicated; it is the single entry point for clients.

  GET  /search/<topic>   -> cache lookup, else a catalog replica (round-robin)
  GET  /info/<id>        -> cache lookup, else a catalog replica (round-robin)
  POST|PUT /purchase/<id>-> an order replica (round-robin); never cached
  POST /invalidate/<id>  -> called by the catalog primary BEFORE/AFTER it writes
                            (server push): removes the item from the cache
  POST /admin/cache/<on|off|clear>, GET /admin/stats   -> experiments/debugging

Cache: integrated in this process, LRU with a maximum number of entries.
Responses carry X-Cache (HIT/MISS/BYPASS) and X-Backend (which replica answered).
"""
import os
import time
import threading
import logging
from collections import OrderedDict
import requests
from flask import Flask, jsonify, Response

CATALOG_URLS = [u for u in os.environ.get("CATALOG_URLS", "http://localhost:5001").split(",") if u]
ORDER_URLS = [u for u in os.environ.get("ORDER_URLS", "http://localhost:5002").split(",") if u]
CACHE_SIZE = int(os.environ.get("CACHE_SIZE", "100"))
cache_enabled = os.environ.get("CACHE_ENABLED", "true").lower() == "true"
PORT = int(os.environ.get("PORT", "5000"))

app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [FRONTEND] %(message)s")
log = logging.getLogger("frontend")


class LRUCache:
    """Thread-safe LRU cache: key -> (status, json body)."""

    def __init__(self, capacity):
        self.capacity = capacity
        self.data = OrderedDict()
        self.lock = threading.Lock()
        self.hits = self.misses = self.invalidations = self.evictions = 0

    def get(self, key):
        with self.lock:
            if key in self.data:
                self.data.move_to_end(key)
                self.hits += 1
                return self.data[key]
            self.misses += 1
            return None

    def put(self, key, value):
        with self.lock:
            self.data[key] = value
            self.data.move_to_end(key)
            while len(self.data) > self.capacity:
                self.data.popitem(last=False)       # evict least recently used
                self.evictions += 1

    def invalidate(self, key):
        with self.lock:
            existed = self.data.pop(key, None) is not None
            self.invalidations += 1
            return existed

    def clear(self):
        with self.lock:
            self.data.clear()

    def stats(self):
        with self.lock:
            total = self.hits + self.misses
            return {"enabled": cache_enabled, "capacity": self.capacity,
                    "size": len(self.data), "hits": self.hits, "misses": self.misses,
                    "hit_ratio": round(self.hits / total, 3) if total else 0.0,
                    "invalidations": self.invalidations, "evictions": self.evictions}


cache = LRUCache(CACHE_SIZE)


class RoundRobin:
    """Per-request round-robin; returns replicas rotated so that the chosen one
    is first and the others are used as fail-over."""

    def __init__(self, urls):
        self.urls, self.i, self.lock = urls, 0, threading.Lock()

    def order(self):
        with self.lock:
            start = self.i % len(self.urls)
            self.i += 1
        return self.urls[start:] + self.urls[:start]


catalog_lb = RoundRobin(CATALOG_URLS)
order_lb = RoundRobin(ORDER_URLS)


def call_backend(lb, method, path, timeout=10):
    """Try replicas in round-robin order; returns (response, replica_url) or (None, None)."""
    for base in lb.order():
        try:
            return requests.request(method, base + path, timeout=timeout), base
        except requests.RequestException as e:
            log.warning("replica %s unreachable: %s", base, e)
    return None, None


def json_response(body, status, cache_state, backend):
    resp = jsonify(body)
    resp.status_code = status
    resp.headers["X-Cache"] = cache_state
    resp.headers["X-Backend"] = backend
    return resp


def cached_read(key, path, label):
    if cache_enabled:
        hit = cache.get(key)
        if hit is not None:
            log.info("%s -> cache HIT", label)
            return json_response(hit[1], hit[0], "HIT", "cache")
    r, base = call_backend(catalog_lb, "GET", path)
    if r is None:
        return json_response({"error": "catalog service unavailable"}, 503, "MISS", "none")
    body = r.json()
    if cache_enabled and r.status_code == 200:
        cache.put(key, (200, body))
    state = "MISS" if cache_enabled else "BYPASS"
    log.info("%s -> cache %s -> %s", label, state, base)
    return json_response(body, r.status_code, state, base)


@app.route("/search/<topic>", methods=["GET"])
def search(topic):
    return cached_read(f"search:{topic.lower()}", f"/search/{topic}", f"search '{topic}'")


@app.route("/info/<int:item_id>", methods=["GET"])
def info(item_id):
    return cached_read(f"info:{item_id}", f"/info/{item_id}", f"info {item_id}")


@app.route("/purchase/<int:item_id>", methods=["POST", "PUT"])
def purchase(item_id):
    r, base = call_backend(order_lb, "POST", f"/purchase/{item_id}")
    if r is None:
        return json_response({"error": "order service unavailable"}, 503, "BYPASS", "none")
    log.info("purchase %d -> %s (HTTP %d)", item_id, base, r.status_code)
    return json_response(r.json(), r.status_code, "BYPASS", base)


@app.route("/invalidate/<int:item_id>", methods=["POST"])
def invalidate(item_id):
    existed = cache.invalidate(f"info:{item_id}")
    log.info("invalidate item %d (was cached: %s)", item_id, existed)
    return jsonify({"invalidated": item_id, "was_cached": existed})


@app.route("/admin/cache/<action>", methods=["POST"])
def admin_cache(action):
    global cache_enabled
    if action == "on":
        cache_enabled = True
    elif action == "off":
        cache_enabled = False
    elif action == "clear":
        cache.clear()
    else:
        return jsonify({"error": "use on|off|clear"}), 400
    log.info("admin: cache %s", action)
    return jsonify(cache.stats())


@app.route("/admin/stats", methods=["GET"])
def admin_stats():
    return jsonify(cache.stats())


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, threaded=True)
