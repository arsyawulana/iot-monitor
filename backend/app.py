"""Backend purwarupa pemantauan sensor: REST ingest + SSE real-time + SQLite."""
import hmac
import json
import os
import queue
import sqlite3
import threading
import time
from pathlib import Path

from flask import Flask, Response, g, jsonify, request, send_from_directory

import schema

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"


def load_dotenv(path):
    """Pemuat .env minimal (tanpa dependensi). Variabel lingkungan asli diutamakan."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def now_ms():
    return int(time.time() * 1000)


class Hub:
    """Pub/sub sederhana untuk klien SSE."""

    def __init__(self):
        self.clients = set()
        self.lock = threading.Lock()

    def subscribe(self):
        q = queue.Queue(maxsize=200)
        with self.lock:
            self.clients.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)

    def publish(self, event, data):
        msg = f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(msg)
                except queue.Full:       # klien lambat: putus, EventSource akan menyambung ulang
                    self.clients.discard(q)


SQL = """
CREATE TABLE IF NOT EXISTS readings(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL, boot_id TEXT NOT NULL, seq INTEGER NOT NULL,
  ts_ms INTEGER NOT NULL, received_ms INTEGER NOT NULL,
  temperature_c REAL NOT NULL, humidity_pct REAL NOT NULL, rssi_dbm INTEGER,
  UNIQUE(device_id, boot_id, seq));
CREATE INDEX IF NOT EXISTS ix_readings_dev_ts ON readings(device_id, ts_ms);
CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts_ms INTEGER NOT NULL,
  level TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS commands(
  id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL, type TEXT NOT NULL,
  value INTEGER NOT NULL, created_ms INTEGER NOT NULL, delivered_ms INTEGER);
"""


def create_app(env=None):
    env = env or os.environ
    for k in ("DEVICE_API_KEY", "ADMIN_TOKEN"):
        if not env.get(k) or env[k].startswith("ganti-"):
            raise RuntimeError(f"{k} belum diatur. Salin .env.example menjadi .env dan isi nilainya.")
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 4096        # payload sensor kecil -> tolak body besar (413)
    db_path = Path(env.get("DB_PATH", "data/monitor.db"))
    if not db_path.is_absolute() and str(db_path) != ":memory:":
        db_path = ROOT / db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    app.config.update(DB_PATH=str(db_path), DEVICE_KEY=env["DEVICE_API_KEY"], ADMIN=env["ADMIN_TOKEN"])
    hub = Hub()
    app.hub = hub

    defaults = {
        "temp_min": 18.0, "temp_max": 30.0, "hum_min": 30.0, "hum_max": 70.0,
        "delayed_after_s": float(env.get("DELAYED_AFTER_S", 6)),
        "offline_after_s": float(env.get("OFFLINE_AFTER_S", 20)),
    }

    def connect():
        c = sqlite3.connect(app.config["DB_PATH"], timeout=10, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        return c

    with connect() as c:
        c.executescript(SQL)
        for k, v in defaults.items():
            c.execute("INSERT OR IGNORE INTO config(key,value) VALUES(?,?)", (k, v))

    def db():
        if "db" not in g:
            g.db = connect()
        return g.db

    @app.teardown_appcontext
    def close_db(_):
        c = g.pop("db", None)
        if c:
            c.close()

    # ---------- util ----------
    def get_config(c):
        return {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM config")}

    def log_event(c, level, kind, message):
        ts = now_ms()
        cur = c.execute("INSERT INTO events(ts_ms,level,kind,message) VALUES(?,?,?,?)",
                        (ts, level, kind, message[:300]))
        c.commit()
        hub.publish("event", {"id": cur.lastrowid, "ts_ms": ts, "level": level, "kind": kind,
                              "message": message[:300]})

    def conn_status(last_received_ms, cfg, t=None):
        if last_received_ms is None:
            return "offline", None
        age = ((t or now_ms()) - last_received_ms) / 1000.0
        if age <= cfg["delayed_after_s"]:
            return "online", age
        if age <= cfg["offline_after_s"]:
            return "delayed", age
        return "offline", age

    def alerts_for(r, cfg):
        a = []
        if r["temperature_c"] > cfg["temp_max"]:
            a.append("suhu_tinggi")
        if r["temperature_c"] < cfg["temp_min"]:
            a.append("suhu_rendah")
        if r["humidity_pct"] > cfg["hum_max"]:
            a.append("kelembapan_tinggi")
        if r["humidity_pct"] < cfg["hum_min"]:
            a.append("kelembapan_rendah")
        return a

    def row_to_reading(r, cfg=None):
        d = {"id": r["id"], "device_id": r["device_id"], "boot_id": r["boot_id"], "seq": r["seq"],
             "ts_ms": r["ts_ms"], "received_ms": r["received_ms"],
             "temperature_c": r["temperature_c"], "humidity_pct": r["humidity_pct"],
             "rssi_dbm": r["rssi_dbm"]}
        if cfg:
            d["alerts"] = alerts_for(r, cfg)
        return d

    def device_snapshot(c, cfg, device_id):
        r = c.execute("SELECT * FROM readings WHERE device_id=? ORDER BY received_ms DESC, id DESC LIMIT 1",
                      (device_id,)).fetchone()
        st, age = conn_status(r["received_ms"] if r else None, cfg)
        # pembacaan "terkini" = ts sensor terbaru (bukan urutan tiba) agar data tertunda tak menimpa nilai baru
        latest = c.execute("SELECT * FROM readings WHERE device_id=? ORDER BY ts_ms DESC, id DESC LIMIT 1",
                           (device_id,)).fetchone()
        pend = c.execute("SELECT id,type,value FROM commands WHERE device_id=? AND delivered_ms IS NULL",
                         (device_id,)).fetchall()
        return {"device_id": device_id, "status": st, "age_s": age,
                "latest": row_to_reading(latest, cfg) if latest else None,
                "pending_commands": [dict(p) for p in pend]}

    # ---------- auth ----------
    def require(kind):
        supplied = request.headers.get("X-Device-Key" if kind == "device" else "X-Admin-Token", "")
        expected = app.config["DEVICE_KEY" if kind == "device" else "ADMIN"]
        return hmac.compare_digest(supplied.encode(), expected.encode())

    def unauthorized():
        return jsonify(error="unauthorized"), 401

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:")
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.errorhandler(413)
    def too_large(_):
        return jsonify(error="payload terlalu besar"), 413

    # ---------- ingest ----------
    @app.post("/api/readings")
    def ingest():
        if not require("device"):
            return unauthorized()
        c = db()
        payload = request.get_json(silent=True)
        clean, errs = schema.validate_reading(payload)
        if errs:
            log_event(c, "warn", "invalid_payload", "Payload ditolak: " + "; ".join(errs)[:200])
            return jsonify(accepted=False, errors=errs), 400
        t = now_ms()
        try:
            cur = c.execute(
                "INSERT INTO readings(device_id,boot_id,seq,ts_ms,received_ms,temperature_c,humidity_pct,rssi_dbm)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (clean["device_id"], clean["boot_id"], clean["seq"], clean["ts"], t,
                 clean["temperature_c"], clean["humidity_pct"], clean["rssi_dbm"]))
            c.commit()
            dup, rid = False, cur.lastrowid
        except sqlite3.IntegrityError:        # kunci (device_id, boot_id, seq) sudah ada -> idempoten
            dup, rid = True, None
        cfg = get_config(c)
        # perintah tertunda dikirim lewat respons (perangkat polling secara implisit)
        pend = c.execute("SELECT id,type,value FROM commands WHERE device_id=? AND delivered_ms IS NULL ORDER BY id",
                         (clean["device_id"],)).fetchall()
        if pend:
            c.execute("UPDATE commands SET delivered_ms=? WHERE device_id=? AND delivered_ms IS NULL",
                      (t, clean["device_id"]))
            c.commit()
        body = {"accepted": True, "duplicate": dup, "commands": [dict(p) for p in pend]}
        if not dup:
            r = c.execute("SELECT * FROM readings WHERE id=?", (rid,)).fetchone()
            hub.publish("reading", row_to_reading(r, cfg))
            hub.publish("status", device_snapshot(c, cfg, clean["device_id"]))
        return jsonify(body), (200 if dup else 201)

    # ---------- baca ----------
    @app.get("/api/health")
    def health():
        db().execute("SELECT 1")
        return jsonify(ok=True, now_ms=now_ms())

    @app.get("/api/state")
    def state():
        c = db()
        cfg = get_config(c)
        ids = [r[0] for r in c.execute("SELECT DISTINCT device_id FROM readings ORDER BY device_id")]
        return jsonify(now_ms=now_ms(), config=cfg,
                       devices=[device_snapshot(c, cfg, d) for d in ids])

    @app.get("/api/readings")
    def readings():
        c = db()
        cfg = get_config(c)
        device_id = request.args.get("device_id", "")
        if not schema.DEVICE_ID_RE.match(device_id):
            return jsonify(error="device_id tidak valid"), 400
        try:
            limit = min(max(int(request.args.get("limit", 200)), 1), 1000)
            after_id = int(request.args.get("after_id", 0))
            since_ms = int(request.args.get("since_ms", 0))
        except ValueError:
            return jsonify(error="parameter harus bilangan bulat"), 400
        rows = c.execute(
            "SELECT * FROM (SELECT * FROM readings WHERE device_id=? AND id>? AND ts_ms>=? "
            "ORDER BY ts_ms DESC, id DESC LIMIT ?) ORDER BY ts_ms ASC, id ASC",
            (device_id, after_id, since_ms, limit)).fetchall()
        return jsonify(readings=[row_to_reading(r, cfg) for r in rows])

    @app.get("/api/events")
    def events():
        try:
            limit = min(max(int(request.args.get("limit", 50)), 1), 200)
        except ValueError:
            return jsonify(error="limit harus bilangan bulat"), 400
        rows = db().execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return jsonify(events=[dict(r) for r in rows])

    # ---------- konfigurasi & perintah (operator) ----------
    @app.put("/api/config")
    def put_config():
        if not require("admin"):
            return unauthorized()
        c = db()
        cur = get_config(c)
        upd, errs = schema.validate_config_update(request.get_json(silent=True), cur)
        if errs:
            return jsonify(error="validasi gagal", errors=errs), 400
        for k, v in upd.items():
            c.execute("UPDATE config SET value=? WHERE key=?", (v, k))
        c.commit()
        cfg = get_config(c)
        log_event(c, "info", "config", "Konfigurasi diubah: " + ", ".join(f"{k}={v:g}" for k, v in upd.items()))
        hub.publish("config", cfg)
        return jsonify(config=cfg)

    @app.post("/api/devices/<device_id>/commands")
    def post_command(device_id):
        if not require("admin"):
            return unauthorized()
        if not schema.DEVICE_ID_RE.match(device_id):
            return jsonify(error="device_id tidak valid"), 400
        cmd, errs = schema.validate_command(request.get_json(silent=True))
        if errs:
            return jsonify(error="validasi gagal", errors=errs), 400
        c = db()
        cur = c.execute("INSERT INTO commands(device_id,type,value,created_ms) VALUES(?,?,?,?)",
                        (device_id, cmd["type"], cmd["value"], now_ms()))
        c.commit()
        log_event(c, "info", "command", f"Perintah {cmd['type']}={cmd['value']} diantrekan untuk {device_id}")
        return jsonify(id=cur.lastrowid, status="queued"), 202

    # ---------- SSE ----------
    @app.get("/api/stream")
    def stream():
        q = hub.subscribe()

        def gen():
            try:
                yield "retry: 2000\n\n"
                while True:
                    try:
                        yield q.get(timeout=10)
                    except queue.Empty:
                        yield ": keepalive\n\n"
            finally:
                hub.unsubscribe(q)

        return Response(gen(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # ---------- pemantau status (online/delayed/offline) ----------
    last_status = {}

    def watcher():
        c = connect()
        while True:
            time.sleep(1)
            try:
                cfg = get_config(c)
                for (d,) in c.execute("SELECT DISTINCT device_id FROM readings").fetchall():
                    snap = device_snapshot(c, cfg, d)
                    if last_status.get(d) != snap["status"]:
                        if d in last_status:
                            lvl = "info" if snap["status"] == "online" else "warn"
                            log_event(c, lvl, "status", f"{d}: {last_status[d]} -> {snap['status']}")
                        last_status[d] = snap["status"]
                        hub.publish("status", snap)
            except Exception as e:  # pemantau tidak boleh mati
                print("watcher error:", e)

    app.start_watcher = lambda: threading.Thread(target=watcher, daemon=True).start()

    # ---------- statis ----------
    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html")

    @app.get("/static/<path:name>")
    def static_files(name):
        return send_from_directory(STATIC, name)

    return app


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    application = create_app()
    application.start_watcher()
    application.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5000)),
                    threaded=True)
