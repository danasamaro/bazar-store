"""
Order microservice (Lab 2: replicated).

Two replicas (order1, order2). The frontend load-balances purchases between them.
  POST|PUT /purchase/<id>   -> verify stock, decrement stock, log the order
  POST     /replicate_order -> internal: peer replica sends us an order record
  GET      /health

Each replica keeps its own orders.csv. After every successful purchase the
record (with a unique order_id) is pushed to the other replica, so both files
contain all orders. Stock correctness does not depend on this server: the
catalog primary serialises all stock updates and refuses to go below zero.
"""
import os
import csv
import uuid
import threading
import logging
from datetime import datetime
import requests
from flask import Flask, jsonify, request

CATALOG_URLS = [u for u in os.environ.get("CATALOG_URLS", "http://localhost:5001").split(",") if u]
PEER_URLS = [u for u in os.environ.get("PEER_URLS", "").split(",") if u]
ORDERS_FILE = os.environ.get("ORDERS_FILE", "/data/orders.csv")
PORT = int(os.environ.get("PORT", "5002"))
REPLICA_NAME = os.environ.get("REPLICA_NAME", "order")

app = Flask(__name__)
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [" + REPLICA_NAME.upper() + "] %(message)s")
log = logging.getLogger("order")

file_lock = threading.Lock()
rr_lock = threading.Lock()
rr_index = 0


def next_catalog_order():
    """Round-robin over catalog replicas; returns the list rotated so that
    the chosen replica is first (the others serve as fail-over)."""
    global rr_index
    with rr_lock:
        start = rr_index % len(CATALOG_URLS)
        rr_index += 1
    return CATALOG_URLS[start:] + CATALOG_URLS[:start]


def catalog_call(method, path, **kw):
    """Call the catalog on the next replica; fail over to the other on error."""
    last = None
    for base in next_catalog_order():
        try:
            return requests.request(method, base + path, timeout=5, **kw)
        except requests.RequestException as e:
            log.warning("catalog replica %s unreachable: %s", base, e)
            last = e
    raise last


def init_orders_file():
    os.makedirs(os.path.dirname(ORDERS_FILE), exist_ok=True)
    if not os.path.exists(ORDERS_FILE):
        with open(ORDERS_FILE, "w", newline="") as f:
            csv.writer(f).writerow(["order_id", "timestamp", "item_id", "title", "taken_by"])


def known_order_ids():
    with open(ORDERS_FILE, newline="") as f:
        return {row[0] for row in csv.reader(f)}


def append_order(order_id, ts, item_id, title, taken_by):
    with file_lock:
        if order_id in known_order_ids():      # idempotent (replication retries)
            return False
        with open(ORDERS_FILE, "a", newline="") as f:
            csv.writer(f).writerow([order_id, ts, item_id, title, taken_by])
        return True


@app.route("/health")
def health():
    return jsonify({"replica": REPLICA_NAME})


@app.route("/purchase/<int:item_id>", methods=["POST", "PUT"])
def purchase(item_id):
    # 1) query the catalog
    try:
        r = catalog_call("GET", f"/info/{item_id}")
    except requests.RequestException:
        return jsonify({"error": "catalog service unavailable"}), 503
    if r.status_code == 404:
        return jsonify({"error": "item not found"}), 404
    book = r.json()

    # 2) verify stock
    if book["quantity"] <= 0:
        log.info("purchase FAILED (out of stock): '%s'", book["title"])
        return jsonify({"success": False, "error": "out of stock"}), 409

    # 3) decrement stock (the catalog primary does this atomically and
    #    refuses if a concurrent purchase took the last copy)
    try:
        u = catalog_call("PUT", f"/update/{item_id}", json={"quantity_delta": -1})
    except requests.RequestException:
        return jsonify({"error": "catalog service unavailable"}), 503
    if u.status_code == 409:
        log.info("purchase FAILED (out of stock, lost race): '%s'", book["title"])
        return jsonify({"success": False, "error": "out of stock"}), 409
    if u.status_code != 200:
        return jsonify({"success": False, "error": "could not update stock"}), 502

    # 4) persist the order locally and replicate it to the peer order server
    order_id = uuid.uuid4().hex
    ts = datetime.now().isoformat()
    append_order(order_id, ts, item_id, book["title"], REPLICA_NAME)
    for peer in PEER_URLS:
        try:
            requests.post(f"{peer}/replicate_order", timeout=3, json={
                "order_id": order_id, "timestamp": ts, "item_id": item_id,
                "title": book["title"], "taken_by": REPLICA_NAME})
        except requests.RequestException as e:
            log.warning("order replication to %s failed: %s", peer, e)

    log.info("bought book '%s' (order %s)", book["title"], order_id[:8])
    return jsonify({"success": True, "message": f"bought book {book['title']}",
                    "order_id": order_id})


@app.route("/replicate_order", methods=["POST"])
def replicate_order():
    o = request.get_json(force=True)
    new = append_order(o["order_id"], o["timestamp"], o["item_id"], o["title"], o["taken_by"])
    if new:
        log.info("replicated order %s ('%s') from peer", o["order_id"][:8], o["title"])
    return jsonify({"ok": True})


if __name__ == "__main__":
    init_orders_file()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
