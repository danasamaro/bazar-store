"""
Catalog microservice (Lab 2: replicated).

Two replicas of this service run (catalog1 = primary, catalog2 = backup).
  * Reads (search/info) are served by ANY replica (the frontend load-balances).
  * Writes (update) are always executed by the PRIMARY. A backup that receives
    an update simply forwards it to the primary. This gives one global order of
    writes, so replicas never diverge and stock can never be oversold.

Write protocol on the primary (strong consistency):
  1. invalidate the item in the frontend cache      (before touching the DB)
  2. write to the local SQLite database
  3. push the new state to every backup replica     (synchronous)
  4. invalidate again                               (closes the window in which a
                                                     read served by a not-yet-updated
                                                     backup could re-fill the cache)

Endpoints
  GET  /search/<topic>       -> [{"id", "title"}]
  GET  /info/<id>            -> {"title", "quantity", "price"}
  PUT  /update/<id>          -> body {"price": 55} and/or {"quantity_delta": -1}
  POST /replicate/<id>       -> internal: primary -> backup, body {"quantity", "price"}
  GET  /health
"""
import os
import time
import sqlite3
import logging
import threading
import requests
from flask import Flask, jsonify, request

DB_PATH = os.environ.get("DB_PATH", "/data/catalog.db")
SELF_URL = os.environ.get("SELF_URL", "http://localhost:5001")
PRIMARY_URL = os.environ.get("PRIMARY_URL", SELF_URL)
PEER_URLS = [u for u in os.environ.get("PEER_URLS", "").split(",") if u]
FRONTEND_URL = os.environ.get("FRONTEND_URL", "")
PORT = int(os.environ.get("PORT", "5001"))
REPLICA_NAME = os.environ.get("REPLICA_NAME", "catalog")
# Optional: artificial delay (ms) on reads, to simulate a slow disk/network
# when benchmarking the cache. Default 0 = no delay.
SIMULATED_LATENCY_MS = float(os.environ.get("SIMULATED_LATENCY_MS", "0"))
IS_PRIMARY = SELF_URL == PRIMARY_URL

app = Flask(__name__)
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [" + REPLICA_NAME.upper() + "] %(message)s")
log = logging.getLogger("catalog")
write_lock = threading.Lock()   # serialises writes on the primary

# (id, title, topic, quantity, price)
INITIAL_BOOKS = [
    (1, "How to get a good grade in DOS in 40 minutes a day", "distributed systems", 10, 50.0),
    (2, "RPCs for Noobs", "distributed systems", 5, 50.0),
    (3, "Xen and the Art of Surviving Undergraduate School", "undergraduate school", 8, 40.0),
    (4, "Cooking for the Impatient Undergrad", "undergraduate school", 7, 30.0),
    # new books added in Lab 2
    (5, "How to finish Project 3 on time", "undergraduate school", 10, 45.0),
    (6, "Why theory classes are so hard", "undergraduate school", 6, 35.0),
    (7, "Spring in the Pioneer Valley", "spring break", 9, 25.0),
]


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = get_conn()
    conn.execute("""CREATE TABLE IF NOT EXISTS books (
        id INTEGER PRIMARY KEY, title TEXT NOT NULL, topic TEXT NOT NULL,
        quantity INTEGER NOT NULL, price REAL NOT NULL)""")
    # INSERT OR IGNORE: an existing Lab-1 database just gets the 3 new books
    conn.executemany("INSERT OR IGNORE INTO books VALUES (?,?,?,?,?)", INITIAL_BOOKS)
    conn.commit()
    conn.close()
    log.info("Database ready (%s, %s)", DB_PATH, "PRIMARY" if IS_PRIMARY else "BACKUP")


def invalidate_cache(item_id):
    """Server push: tell the frontend to drop this item. Returns elapsed ms."""
    if not FRONTEND_URL:
        return 0.0
    t0 = time.perf_counter()
    try:
        requests.post(f"{FRONTEND_URL}/invalidate/{item_id}", timeout=2)
    except requests.RequestException as e:
        log.warning("cache invalidation failed for item %d: %s", item_id, e)
    return (time.perf_counter() - t0) * 1000


def replicate_to_peers(item_id, state):
    """Push the new state of an item to all backups. Returns elapsed ms."""
    t0 = time.perf_counter()
    for peer in PEER_URLS:
        try:
            requests.post(f"{peer}/replicate/{item_id}", json=state, timeout=3)
        except requests.RequestException as e:
            log.warning("replication to %s failed: %s", peer, e)
    return (time.perf_counter() - t0) * 1000


def simulate_latency():
    if SIMULATED_LATENCY_MS > 0:
        time.sleep(SIMULATED_LATENCY_MS / 1000.0)


@app.route("/health")
def health():
    return jsonify({"replica": REPLICA_NAME, "primary": IS_PRIMARY})


@app.route("/search/<topic>", methods=["GET"])
def search(topic):
    simulate_latency()
    conn = get_conn()
    rows = conn.execute("SELECT id, title FROM books WHERE LOWER(topic) = LOWER(?)",
                        (topic,)).fetchall()
    conn.close()
    result = [{"id": r["id"], "title": r["title"]} for r in rows]
    log.info("search topic='%s' -> %d result(s)", topic, len(result))
    return jsonify(result)


@app.route("/info/<int:item_id>", methods=["GET"])
def info(item_id):
    simulate_latency()
    conn = get_conn()
    r = conn.execute("SELECT * FROM books WHERE id = ?", (item_id,)).fetchone()
    conn.close()
    if r is None:
        log.info("info id=%d -> not found", item_id)
        return jsonify({"error": "item not found"}), 404
    log.info("info id=%d -> '%s' qty=%d price=%.2f", item_id, r["title"], r["quantity"], r["price"])
    return jsonify({"title": r["title"], "quantity": r["quantity"], "price": r["price"]})


@app.route("/update/<int:item_id>", methods=["PUT"])
def update(item_id):
    data = request.get_json(silent=True) or {}

    # ---- backup: forward the write to the primary ----
    if not IS_PRIMARY:
        log.info("update id=%d received on backup -> forwarding to primary", item_id)
        try:
            r = requests.put(f"{PRIMARY_URL}/update/{item_id}", json=data, timeout=10)
            return jsonify(r.json()), r.status_code
        except requests.RequestException as e:
            log.error("primary unreachable: %s", e)
            return jsonify({"error": "primary catalog unavailable"}), 503

    # ---- primary ----
    with write_lock:
        t_start = time.perf_counter()
        conn = get_conn()
        try:
            row = conn.execute("SELECT * FROM books WHERE id=?", (item_id,)).fetchone()
            if row is None:
                return jsonify({"error": "item not found"}), 404

            new_qty = row["quantity"] + int(data.get("quantity_delta", 0))
            new_price = float(data["price"]) if "price" in data else row["price"]
            if new_qty < 0:
                return jsonify({"error": "insufficient stock"}), 409

            t_inv = invalidate_cache(item_id)                   # 1) before the write
            conn.execute("UPDATE books SET quantity=?, price=? WHERE id=?",
                         (new_qty, new_price, item_id))          # 2) local write
            conn.commit()
            state = {"quantity": new_qty, "price": new_price}
            t_rep = replicate_to_peers(item_id, state)           # 3) sync to backups
            t_inv += invalidate_cache(item_id)                   # 4) after replication
            total = (time.perf_counter() - t_start) * 1000
            log.info("update id=%d body=%s -> qty=%d price=%.2f "
                     "(invalidate %.1f ms, replicate %.1f ms, total %.1f ms)",
                     item_id, data, new_qty, new_price, t_inv, t_rep, total)
            return jsonify({"title": row["title"], "quantity": new_qty, "price": new_price,
                            "timing_ms": {"invalidate": round(t_inv, 2),
                                          "replicate": round(t_rep, 2),
                                          "total": round(total, 2)}})
        finally:
            conn.close()


@app.route("/replicate/<int:item_id>", methods=["POST"])
def replicate(item_id):
    """Internal: apply the state pushed by the primary."""
    s = request.get_json(force=True)
    conn = get_conn()
    conn.execute("UPDATE books SET quantity=?, price=? WHERE id=?",
                 (s["quantity"], s["price"], item_id))
    conn.commit()
    conn.close()
    log.info("replicated id=%d from primary -> qty=%d price=%.2f",
             item_id, s["quantity"], s["price"])
    return jsonify({"ok": True})


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
