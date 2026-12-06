"""Validasi kontrak payload (schema v1). Tanpa dependensi eksternal."""
import re
import time

SCHEMA_VERSION = 1
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
BOOT_ID_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")
ALLOWED_KEYS = {"v", "device_id", "boot_id", "seq", "ts", "temperature_c",
                "humidity_pct", "rssi_dbm"}
REQUIRED_KEYS = ALLOWED_KEYS - {"rssi_dbm"}
MAX_FUTURE_MS = 5 * 60 * 1000          # ts tidak boleh >5 menit di masa depan
MIN_TS_MS = 1_577_836_800_000          # 2020-01-01; menolak jam perangkat belum sinkron (1970)


def _is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def validate_reading(p, now_ms=None):
    """Kembalikan (data_bersih, daftar_error). Jika ada error, data_bersih = None."""
    now_ms = now_ms or int(time.time() * 1000)
    if not isinstance(p, dict):
        return None, ["payload harus berupa objek JSON"]
    errs = []
    for k in sorted(set(p) - ALLOWED_KEYS):
        errs.append(f"field tidak dikenal: {k}")
    for k in sorted(REQUIRED_KEYS - set(p)):
        errs.append(f"field wajib hilang: {k}")
    if errs:
        return None, errs

    if p["v"] != SCHEMA_VERSION or isinstance(p["v"], bool):
        errs.append(f"v harus {SCHEMA_VERSION}")
    if not (isinstance(p["device_id"], str) and DEVICE_ID_RE.match(p["device_id"])):
        errs.append("device_id harus string [A-Za-z0-9_-] 1-32 karakter")
    if not (isinstance(p["boot_id"], str) and BOOT_ID_RE.match(p["boot_id"])):
        errs.append("boot_id harus string alfanumerik 1-32 karakter")
    if not (isinstance(p["seq"], int) and not isinstance(p["seq"], bool) and 0 <= p["seq"] <= 2**31 - 1):
        errs.append("seq harus bilangan bulat 0..2147483647")
    if not (isinstance(p["ts"], int) and not isinstance(p["ts"], bool)):
        errs.append("ts harus bilangan bulat (epoch milidetik UTC)")
    elif p["ts"] < MIN_TS_MS:
        errs.append("ts tidak masuk akal (sebelum 2020; jam perangkat belum sinkron?)")
    elif p["ts"] > now_ms + MAX_FUTURE_MS:
        errs.append("ts terlalu jauh di masa depan")
    if not (_is_num(p["temperature_c"]) and -40 <= p["temperature_c"] <= 85):
        errs.append("temperature_c harus angka -40..85")
    if not (_is_num(p["humidity_pct"]) and 0 <= p["humidity_pct"] <= 100):
        errs.append("humidity_pct harus angka 0..100")
    if "rssi_dbm" in p and not (isinstance(p["rssi_dbm"], int) and not isinstance(p["rssi_dbm"], bool)
                                and -120 <= p["rssi_dbm"] <= 0):
        errs.append("rssi_dbm harus bilangan bulat -120..0")
    if errs:
        return None, errs
    clean = dict(p)
    clean["temperature_c"] = round(float(p["temperature_c"]), 2)
    clean["humidity_pct"] = round(float(p["humidity_pct"]), 2)
    clean.setdefault("rssi_dbm", None)
    return clean, []


CONFIG_SPEC = {  # key: (min, max)
    "temp_min": (-40, 85), "temp_max": (-40, 85),
    "hum_min": (0, 100), "hum_max": (0, 100),
    "delayed_after_s": (1, 3600), "offline_after_s": (2, 86400),
}


def validate_config_update(body, current):
    """Validasi pembaruan konfigurasi parsial. Kembalikan (update, errors)."""
    if not isinstance(body, dict) or not body:
        return None, ["body harus objek JSON tidak kosong"]
    errs, upd = [], {}
    for k, v in body.items():
        if k not in CONFIG_SPEC:
            errs.append(f"kunci konfigurasi tidak dikenal: {k}")
            continue
        lo, hi = CONFIG_SPEC[k]
        if not _is_num(v) or not (lo <= v <= hi):
            errs.append(f"{k} harus angka {lo}..{hi}")
        else:
            upd[k] = float(v)
    if errs:
        return None, errs
    merged = {**current, **upd}
    if merged["temp_min"] >= merged["temp_max"]:
        errs.append("temp_min harus < temp_max")
    if merged["hum_min"] >= merged["hum_max"]:
        errs.append("hum_min harus < hum_max")
    if merged["delayed_after_s"] >= merged["offline_after_s"]:
        errs.append("delayed_after_s harus < offline_after_s")
    return (None, errs) if errs else (upd, [])


def validate_command(body):
    if not isinstance(body, dict):
        return None, ["body harus objek JSON"]
    if set(body) != {"type", "value"}:
        return None, ["body harus berisi tepat: type, value"]
    if body["type"] != "set_interval":
        return None, ["type perintah tidak didukung (hanya: set_interval)"]
    v = body["value"]
    if not (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 60):
        return None, ["value harus bilangan bulat 1..60 (detik)"]
    return {"type": "set_interval", "value": v}, []
