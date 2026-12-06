import sys, time, json
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
import app as appmod
import schema

DEV, ADM = "kunci-perangkat-uji", "token-operator-uji"


@pytest.fixture
def client(tmp_path):
    a = appmod.create_app({"DEVICE_API_KEY": DEV, "ADMIN_TOKEN": ADM, "DB_PATH": str(tmp_path / "t.db"),
                           "DELAYED_AFTER_S": "6", "OFFLINE_AFTER_S": "20"})
    return a.test_client()


def payload(seq=1, **kw):
    p = {"v": 1, "device_id": "esp32-01", "boot_id": "abc123", "seq": seq,
         "ts": int(time.time() * 1000), "temperature_c": 25.5, "humidity_pct": 55.0, "rssi_dbm": -60}
    p.update(kw)
    return p


def post(client, p, key=DEV):
    return client.post("/api/readings", json=p, headers={"X-Device-Key": key})


# ---- ingest & keamanan ----
def test_valid_ingest_stored(client):
    r = post(client, payload())
    assert r.status_code == 201 and r.json["accepted"] and not r.json["duplicate"]
    st = client.get("/api/state").json
    assert st["devices"][0]["latest"]["temperature_c"] == 25.5
    assert st["devices"][0]["status"] == "online"


def test_missing_or_wrong_key_rejected(client):
    assert client.post("/api/readings", json=payload()).status_code == 401
    assert post(client, payload(), key="salah").status_code == 401
    assert client.get("/api/state").json["devices"] == []


@pytest.mark.parametrize("mut", [
    {"temperature_c": "25"}, {"temperature_c": 200}, {"humidity_pct": -1}, {"humidity_pct": True},
    {"seq": -1}, {"seq": 1.5}, {"ts": 1000}, {"ts": int(time.time() * 1000) + 10**9},
    {"device_id": "a b; DROP TABLE"}, {"v": 2}, {"boot_id": ""}, {"rssi_dbm": 5}, {"extra": 1},
])
def test_invalid_payloads_rejected(client, mut):
    r = post(client, payload(**mut))
    assert r.status_code == 400 and r.json["errors"]
    assert client.get("/api/state").json["devices"] == []


def test_missing_field_and_non_object(client):
    p = payload(); del p["humidity_pct"]
    assert post(client, p).status_code == 400
    assert post(client, [1, 2]).status_code == 400
    r = client.post("/api/readings", data="bukan json", headers={"X-Device-Key": DEV, "Content-Type": "application/json"})
    assert r.status_code == 400


def test_oversize_body_rejected(client):
    r = client.post("/api/readings", data="x" * 5000, headers={"X-Device-Key": DEV, "Content-Type": "application/json"})
    assert r.status_code == 413


def test_invalid_payload_logged_as_event(client):
    post(client, payload(temperature_c=999))
    ev = client.get("/api/events").json["events"]
    assert ev[0]["kind"] == "invalid_payload"


# ---- idempotensi / duplikasi ----
def test_duplicate_is_idempotent(client):
    assert post(client, payload(seq=5)).status_code == 201
    r = post(client, payload(seq=5))
    assert r.status_code == 200 and r.json["duplicate"]
    rows = client.get("/api/readings?device_id=esp32-01").json["readings"]
    assert len(rows) == 1


def test_same_seq_after_reboot_is_new_reading(client):
    post(client, payload(seq=1, boot_id="boot1"))
    assert post(client, payload(seq=1, boot_id="boot2")).status_code == 201


def test_history_sorted_by_device_timestamp_for_late_data(client):
    t = int(time.time() * 1000)
    post(client, payload(seq=1, ts=t))
    post(client, payload(seq=2, ts=t - 30000))      # data tertunda (store-and-forward)
    rows = client.get("/api/readings?device_id=esp32-01").json["readings"]
    assert [r["seq"] for r in rows] == [2, 1]
    assert client.get("/api/state").json["devices"][0]["latest"]["seq"] == 1   # nilai terkini tak tertimpa


def test_history_after_id_and_limit(client):
    for i in range(5):
        post(client, payload(seq=i))
    rows = client.get("/api/readings?device_id=esp32-01&after_id=3").json["readings"]
    assert len(rows) == 2
    assert len(client.get("/api/readings?device_id=esp32-01&limit=2").json["readings"]) == 2
    assert client.get("/api/readings?device_id=esp32-01&limit=abc").status_code == 400
    assert client.get("/api/readings?device_id=../x").status_code == 400


# ---- status koneksi & alert ----
def test_connection_status_transitions(client):
    cfg = {"delayed_after_s": 6, "offline_after_s": 20}
    import time as _t
    f = None
    a = client.application
    # fungsi status diuji lewat state dengan memanipulasi received_ms
    post(client, payload())
    import sqlite3
    con = sqlite3.connect(a.config["DB_PATH"])
    for age, expect in [(1, "online"), (10, "delayed"), (60, "offline")]:
        con.execute("UPDATE readings SET received_ms=?", (int(time.time() * 1000) - age * 1000,)); con.commit()
        assert client.get("/api/state").json["devices"][0]["status"] == expect


def test_alert_flags(client):
    post(client, payload(temperature_c=35, humidity_pct=20))
    al = client.get("/api/state").json["devices"][0]["latest"]["alerts"]
    assert set(al) == {"suhu_tinggi", "kelembapan_rendah"}


# ---- konfigurasi & perintah ----
def test_config_requires_admin_and_validates(client):
    assert client.put("/api/config", json={"temp_max": 28}).status_code == 401
    h = {"X-Admin-Token": ADM}
    assert client.put("/api/config", json={"temp_max": 28}, headers=h).json["config"]["temp_max"] == 28
    for bad in [{"temp_max": "x"}, {"temp_max": 10}, {"foo": 1}, {"hum_max": 500}, {}, {"delayed_after_s": 50}]:
        assert client.put("/api/config", json=bad, headers=h).status_code == 400
    assert client.put("/api/config", json={"temp_max": 28}, headers={"X-Device-Key": DEV}).status_code == 401


def test_config_changes_alert_evaluation(client):
    post(client, payload(temperature_c=27))
    assert client.get("/api/state").json["devices"][0]["latest"]["alerts"] == []
    client.put("/api/config", json={"temp_max": 26}, headers={"X-Admin-Token": ADM})
    assert client.get("/api/state").json["devices"][0]["latest"]["alerts"] == ["suhu_tinggi"]


def test_command_flow(client):
    h = {"X-Admin-Token": ADM}
    assert client.post("/api/devices/esp32-01/commands", json={"type": "set_interval", "value": 5}).status_code == 401
    for bad in [{"type": "reboot", "value": 1}, {"type": "set_interval", "value": 0},
                {"type": "set_interval", "value": 99}, {"type": "set_interval"}, {"type": "set_interval", "value": "5"}]:
        assert client.post("/api/devices/esp32-01/commands", json=bad, headers=h).status_code == 400
    assert client.post("/api/devices/esp32-01/commands", json={"type": "set_interval", "value": 5}, headers=h).status_code == 202
    r = post(client, payload(seq=1))
    assert r.json["commands"] == [{"id": 1, "type": "set_interval", "value": 5}]
    assert post(client, payload(seq=2)).json["commands"] == []      # terkirim sekali


def test_security_headers_and_secret_required():
    with pytest.raises(RuntimeError):
        appmod.create_app({"DEVICE_API_KEY": "", "ADMIN_TOKEN": "x"})
    with pytest.raises(RuntimeError):
        appmod.create_app({"DEVICE_API_KEY": "ganti-dengan-kunci", "ADMIN_TOKEN": "x"})


def test_headers(client):
    r = client.get("/api/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and "default-src 'self'" in r.headers["Content-Security-Policy"]
