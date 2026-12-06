"""Simulator edge: meniru ESP32 + sensor DHT22 (suhu & kelembapan).

Yang DISIMULASIKAN : nilai sensor (model sinusoidal + derau) dan gangguan jaringan.
Yang NYATA         : kontrak payload, HTTP ke backend, autentikasi kunci perangkat, buffering
                     store-and-forward, penerimaan perintah dari backend.
Logika sama dengan firmware ESP32 di edge/esp32_dht22/esp32_dht22.ino.
"""
import argparse, json, math, os, random, secrets, sys, time, urllib.request, urllib.error
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env():
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def window(s):
    """'30:20' -> (mulai_detik, durasi_detik)"""
    if not s:
        return None
    a, b = s.split(":")
    return float(a), float(b)


def in_window(w, t):
    return bool(w) and w[0] <= t < w[0] + w[1]


def main():
    load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:5000")
    ap.add_argument("--device-id", default="esp32-01")
    ap.add_argument("--interval", type=float, default=2.0, help="periode sampling awal (detik)")
    ap.add_argument("--duration", type=float, default=0, help="berhenti setelah N detik (0 = selamanya)")
    ap.add_argument("--outage", help="MULAI:DURASI detik; jaringan terputus (data di-buffer lalu dikirim ulang)")
    ap.add_argument("--spike", help="MULAI:DURASI detik; suhu naik melewati ambang")
    ap.add_argument("--invalid-rate", type=float, default=0.0, help="peluang mengirim payload rusak (0..1)")
    ap.add_argument("--duplicate-rate", type=float, default=0.0, help="peluang mengirim ulang payload yang sama")
    ap.add_argument("--demo", action="store_true", help="skenario demo: spike 25:20, outage 60:30, 5%% payload rusak")
    ap.add_argument("--seed", type=int, default=None)
    a = ap.parse_args()
    if a.demo:
        a.spike, a.outage, a.invalid_rate = a.spike or "25:20", a.outage or "60:30", a.invalid_rate or 0.05
    key = os.environ.get("DEVICE_API_KEY")
    if not key:
        sys.exit("DEVICE_API_KEY belum diatur (isi .env atau variabel lingkungan).")
    rnd = random.Random(a.seed)
    outage, spike = window(a.outage), window(a.spike)
    boot_id, seq, interval = secrets.token_hex(4), 0, a.interval
    buf = deque(maxlen=500)                       # buffer store-and-forward (RAM terbatas di MCU)
    t0 = time.time()

    def send(p):
        """Kembalikan (kategori, body). kategori: ok | dup | reject | auth | fail"""
        if in_window(outage, time.time() - t0):
            return "fail", None                   # simulasi jaringan putus
        req = urllib.request.Request(a.url + "/api/readings", data=json.dumps(p).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-Device-Key": key})
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                body = json.loads(r.read())
                return ("dup" if body.get("duplicate") else "ok"), body
        except urllib.error.HTTPError as e:
            if e.code == 400: return "reject", None
            if e.code == 401: return "auth", None
            return "fail", None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            return "fail", None

    def apply(body):
        nonlocal interval
        for c in (body or {}).get("commands", []):
            if c["type"] == "set_interval":
                interval = float(c["value"])
                print(f"[cmd] interval sampling -> {interval:g}s", flush=True)

    print(f"[edge] {a.device_id} boot={boot_id} -> {a.url} interval={interval}s", flush=True)
    try:
        while True:
            t = time.time() - t0
            if a.duration and t > a.duration:
                break
            temp = 25 + 1.5 * math.sin(t / 40) + rnd.gauss(0, 0.15)
            hum = 55 + 6 * math.sin(t / 55 + 1) + rnd.gauss(0, 0.4)
            if in_window(spike, t):
                temp += 9 * min(1, (t - spike[0]) / 5)
            seq += 1
            p = {"v": 1, "device_id": a.device_id, "boot_id": boot_id, "seq": seq,
                 "ts": int(time.time() * 1000), "temperature_c": round(temp, 2),
                 "humidity_pct": round(max(0, min(100, hum)), 2), "rssi_dbm": int(-55 + rnd.gauss(0, 3))}
            buf.append(p)

            if rnd.random() < a.invalid_rate:      # injeksi payload rusak (tidak masuk buffer)
                bad = dict(p, temperature_c=rnd.choice(["NaN", 999, None]))
                cat, _ = send(bad)
                print(f"[tx] payload rusak -> {cat}", flush=True)

            sent = 0
            while buf and sent < 15:               # kirim yang tertua dulu; kuras buffer bertahap
                head = buf[0]
                cat, body = send(head)
                if cat in ("ok", "dup"):
                    buf.popleft(); sent += 1; apply(body)
                    if rnd.random() < a.duplicate_rate:
                        send(head)                 # retransmisi -> harus ditangani idempoten
                elif cat == "reject":
                    buf.popleft()                  # payload invalid tak boleh dikirim ulang selamanya
                else:
                    break                          # jaringan/auth gagal: simpan, coba lagi nanti
            tag = "terkirim" if sent else f"buffer={len(buf)}"
            print(f"[tx] seq={seq} T={p['temperature_c']} RH={p['humidity_pct']} {tag}"
                  + (f" (kuras {sent})" if sent > 1 else ""), flush=True)
            time.sleep(interval)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
