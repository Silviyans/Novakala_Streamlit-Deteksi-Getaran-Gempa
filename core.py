"""Novakala M1 - logika inti dashboard (tanpa Streamlit, bisa dites terpisah).

Isi:
- parse_line      : membaca baris CSV / pesan '#' dari ESP32
- SerialSource    : membaca ESP32 lewat USB (pyserial) di thread terpisah
- Monitor         : buffer data bersama + pelacak status
- StatusTracker   : AMAN / SIAGA / BAHAYA / EVAKUASI + log kejadian
- evaluate        : evaluasi otomatis (rule-based) dari data
- data denah, teks pengumuman, info mitigasi, BMKG, sirene cadangan
"""
from __future__ import annotations

import collections
import io
import json
import math
import threading
import time
import re
import urllib.error
import urllib.request
import wave

RATE_HZ = 50                 # firmware sampling 20 ms
BUFFER_SECONDS = 600         # simpan 10 menit terakhir di memori
RED_STA_DEFAULT = 8.0        # harus sama dengan RED_STA di firmware

FIELDS = ("seq", "uptime_us", "ax", "ay", "az", "v", "sta", "lta", "ratio",
          "sens", "level", "ready", "muted", "missed")
GYRO_FIELDS = ("gx", "gy", "gz")   # firmware v0.1.4+, derajat/detik
INT_FIELDS = {"seq", "uptime_us", "level", "ready", "muted", "missed"}


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------
def parse_line(line: str):
    """Kembalikan ('data', dict) | ('error'|'info', pesan) | ('header', str) | None."""
    line = line.strip()
    if not line:
        return None
    if line.startswith("#"):
        msg = line[1:].strip()
        return ("error" if "ERROR" in msg.upper() else "info", msg)
    if line.startswith("seq,"):
        return ("header", line)
    parts = line.split(",")
    if len(parts) not in (len(FIELDS), len(FIELDS) + len(GYRO_FIELDS)):
        return None  # log boot ESP32 atau baris rusak
    try:
        d = {k: (int(p) if k in INT_FIELDS else float(p)) for k, p in zip(FIELDS + GYRO_FIELDS, parts)}
    except ValueError:
        return None
    return ("data", d)


# --------------------------------------------------------------------------
# Status
# --------------------------------------------------------------------------
STATUS_INFO = {
    "AMAN": dict(
        label="AMAN", emoji="🟢", color="#16a34a",
        desc="Tidak terdeteksi getaran berbahaya.",
        announce="Status aman. Tidak terdeteksi getaran berbahaya. Tetap tenang dan tetap waspada.",
        actions=["Lanjutkan aktivitas seperti biasa.",
                 "Pastikan jalur evakuasi tidak terhalang.",
                 "Kenali titik lindung dan titik kumpul terdekat."]),
    "SIAGA": dict(
        label="SIAGA", emoji="🟡", color="#eab308",
        desc="Terdeteksi getaran sedang. Bersiap untuk berlindung.",
        announce=("Perhatian. Status siaga. Terdeteksi getaran sedang. "
                  "Hentikan aktivitas, jauhi kaca, lemari, dan benda yang bisa jatuh. "
                  "Bersiap untuk berlindung."),
        actions=["Hentikan aktivitas, tetap tenang.",
                 "Jauhi jendela kaca, lemari, rak, dan lampu gantung.",
                 "Dekati meja kokoh atau titik lindung terdekat.",
                 "Matikan kompor / peralatan listrik jika aman dilakukan."]),
    "BAHAYA": dict(
        label="BAHAYA", emoji="🔴", color="#dc2626",
        desc="Guncangan kuat! Merunduk, berlindung, berpegangan.",
        announce=("Peringatan! Status bahaya. Terdeteksi guncangan kuat. "
                  "Segera merunduk, berlindung di bawah meja yang kokoh, dan berpegangan. "
                  "Lindungi kepala dan leher. Jangan berlari keluar selama guncangan."),
        actions=["MERUNDUK – BERLINDUNG – BERPEGANGAN (di bawah meja kokoh).",
                 "Lindungi kepala dan leher dengan tangan atau tas.",
                 "Jangan berlari keluar selama guncangan berlangsung.",
                 "Jangan menggunakan lift.",
                 "Setelah guncangan berhenti, bersiap evakuasi."]),
    "EVAKUASI": dict(
        label="PERLU EVAKUASI", emoji="🚨", color="#991b1b",
        desc="Guncangan kuat berkepanjangan. Evakuasi setelah guncangan berhenti.",
        announce=("Peringatan evakuasi! Setelah guncangan berhenti, segera keluar gedung "
                  "melalui jalur evakuasi terdekat dengan tertib. Jangan gunakan lift. "
                  "Jangan kembali ke dalam gedung. Menuju titik kumpul."),
        actions=["Tunggu guncangan berhenti, lalu keluar dengan tertib (jangan berdesakan).",
                 "Ikuti jalur evakuasi pada denah menuju titik kumpul.",
                 "Gunakan tangga, JANGAN lift. Lindungi kepala.",
                 "Bantu anak-anak, lansia, dan penyandang disabilitas.",
                 "Jangan kembali ke dalam gedung sebelum dinyatakan aman.",
                 "Waspada gempa susulan; jauhi gedung, tiang, dan pohon."]),
    "KALIBRASI": dict(
        label="KALIBRASI", emoji="⏳", color="#2563eb",
        desc="Sensor sedang kalibrasi. Jangan sentuh sensor ±10 detik.",
        announce="", actions=["Biarkan sensor diam sampai kalibrasi selesai."]),
    "TERPUTUS": dict(
        label="DATA TERPUTUS", emoji="🔌", color="#6b7280",
        desc="Tidak ada data dari alat. Cek kabel USB / port.",
        announce="", actions=["Cek kabel USB dan port COM.", "Tutup Serial Monitor Arduino IDE."]),
    "ERROR": dict(
        label="SENSOR ERROR", emoji="⚠️", color="#7c3aed",
        desc="Alat melaporkan error sensor.",
        announce="Perhatian. Sensor gempa bermasalah. Pemantauan getaran tidak aktif. Periksa alat.",
        actions=["Cek kabel sensor (SDA 21, SCL 22, VCC, GND).", "Restart ESP32."]),
    "MENUNGGU": dict(
        label="MENUNGGU DATA", emoji="⏸️", color="#6b7280",
        desc="Belum ada data. Pilih sumber data di sidebar, atau tunggu alat mengirim data.", announce="", actions=[]),
}
ALARM_ORDER = {"AMAN": 0, "SIAGA": 1, "BAHAYA": 2, "EVAKUASI": 3}


class StatusTracker:
    """Melacak level dari alat, kapan perlu evakuasi, dan log kejadian."""

    def __init__(self, evac_seconds=5.0, evac_sta=15.0):
        self.evac_seconds = evac_seconds
        self.evac_sta = evac_sta
        self.merge_gap = 10.0          # detik tenang sebelum kejadian dianggap selesai
        self.reset()

    def reset(self):
        self.level = 0
        self.ready = False
        self.l2_since = None
        self.evac = False
        self.evac_since = None
        self.cur_event = None
        self.events = []

    def reset_evac(self):
        self.evac = False
        self.evac_since = None
        self.l2_since = None

    def update(self, d, t):
        self.ready = bool(d["ready"])
        lvl = d["level"] if self.ready else 0
        self.level = lvl
        if lvl == 2:
            if self.l2_since is None:
                self.l2_since = t
            if not self.evac and t - self.l2_since >= self.evac_seconds:   # evakuasi hanya setelah bahaya >= 5 detik
                self.evac, self.evac_since = True, t
        else:
            self.l2_since = None
        if lvl >= 1:
            ev = self.cur_event
            if ev is None:
                ev = self.cur_event = dict(start=t, end=None, peak_sta=0.0, peak_v=0.0,
                                           max_level=lvl, evac=False)
            ev["calm_since"] = None
            ev["peak_sta"] = max(ev["peak_sta"], d["sta"])
            ev["peak_v"] = max(ev["peak_v"], d["v"])
            ev["max_level"] = max(ev["max_level"], lvl)
            ev["evac"] = ev["evac"] or self.evac
        elif self.cur_event is not None:
            # jeda tenang pendek (< MERGE_GAP detik) dianggap kejadian yang sama
            ev = self.cur_event
            if ev.get("calm_since") is None:
                ev["calm_since"] = t
            ev["evac"] = ev["evac"] or self.evac
            if t - ev["calm_since"] >= self.merge_gap:
                ev["end"] = ev.pop("calm_since")
                self.events.append(ev)
                self.events = self.events[-200:]
                self.cur_event = None

    def all_events(self):
        evs = list(self.events)
        if self.cur_event:
            evs.append(dict(self.cur_event))
        return evs


# --------------------------------------------------------------------------
# Monitor (buffer bersama)
# --------------------------------------------------------------------------
class Monitor:
    def __init__(self):
        self.lock = threading.Lock()
        self.samples = collections.deque(maxlen=RATE_HZ * BUFFER_SECONDS)
        self.messages = collections.deque(maxlen=200)
        self.tracker = StatusTracker()
        self.fault = None
        self.last_rx = 0.0
        self.count = 0
        self.source = None
        # relay ke layar Novakala (novakala_live.html) lewat Server-Sent Events
        self.relay_lock = threading.Lock()
        self.relay_clients = set()
        self.relay_recent = collections.deque(maxlen=RATE_HZ * 3)
        self.relay_info = collections.deque(maxlen=15)
        # Machine Learning
        self.ml = None                     # MLPredictor
        self.ml_send = True                # kirim hasil prediksi ke ESP32 (lampu & buzzer)
        self.ml_step = RATE_HZ // 2        # prediksi tiap 0,5 detik
        self.ml_votes = collections.deque(maxlen=3)
        self.ml_last = None
        self.ml_hist = collections.deque(maxlen=1200)   # ±10 menit riwayat prediksi
        self.ml_error = None
        self.ml_job = None
        self.ml_cv = threading.Condition()
        threading.Thread(target=self._ml_worker, daemon=True).start()

    # dipanggil dari thread sumber data
    def push(self, d):
        t = time.time()
        d["t"] = t
        with self.lock:
            self.samples.append(d)
            self.count += 1
            self.last_rx = t
            self.tracker.update(d, t)
            due = (self.ml is not None and d.get("ready") and self.count % self.ml_step == 0
                   and len(self.samples) >= self.ml.win)
            window = list(self.samples)[-self.ml.win:] if due else None
        if due:
            with self.ml_cv:
                self.ml_job = (window, t)      # hanya jendela terbaru yang diproses
                self.ml_cv.notify()

    def _ml_worker(self):
        while True:
            with self.ml_cv:
                while self.ml_job is None:
                    self.ml_cv.wait()
                window, t = self.ml_job
                self.ml_job = None
            try:
                self._ml_predict(window, t)
            except Exception as e:
                self.ml_error = repr(e)

    # ---- relay baris mentah ke layar Novakala ----
    def relay(self, line):
        line = line.strip()
        if not line:
            return
        with self.relay_lock:
            (self.relay_info if line.startswith("#") else self.relay_recent).append(line)
            for q in list(self.relay_clients):
                try:
                    q.put_nowait(line)
                except Exception:
                    pass   # layar lambat: lewati baris ini

    # ---- Machine Learning ----
    def load_model(self, path):
        self.ml = MLPredictor(path)
        self.ml_votes.clear()
        self.message("info", f"Model ML dimuat: {self.ml.name}")
        return self.ml

    def _ml_predict(self, window, t):
        try:
            label, conf, probs = self.ml.predict(window)
        except Exception as e:
            self.ml_error = f"{e!r}"
            return
        self.ml_error = None
        # haluskan: ambil suara terbanyak dari 3 prediksi terakhir (1,5 detik) supaya lampu tidak berkedip
        self.ml_votes.append(label)
        final = max(set(self.ml_votes), key=list(self.ml_votes).count)
        idx = ML_CLASSES.index(final) if final in ML_CLASSES else 0
        with self.lock:
            self.ml_last = dict(t=t, raw=label, label=final, conf=conf, probs=probs, idx=idx)
            self.ml_hist.append((t, idx, conf))
        p = [probs.get(c, 0.0) for c in ML_CLASSES]
        self.relay(f"@ML,{final},{conf:.3f},{p[0]:.3f},{p[1]:.3f},{p[2]:.3f},{int(self.ml_send)},{self.ml.name}")
        if self.ml_send and self.source is not None and hasattr(self.source, "send"):
            self.source.send(f"P{idx}\n")

    def message(self, kind, msg, dari_alat=False):
        if not dari_alat:     # pesan dari laptop (pesan ESP32 sudah diteruskan apa adanya)
            self.relay(f"# INFO [laptop] {msg}")
        with self.lock:
            self.messages.append((time.time(), kind, msg))
            if kind == "error":
                self.fault = msg
            elif "Keep sensor stationary" in msg:
                # alat baru restart -> fault lama sudah tidak berlaku
                self.fault = None

    # dipanggil dari UI
    def set_source(self, src):
        old = self.source
        if old is not None:
            old.stop()
        with self.lock:
            self.samples.clear()
            self.tracker.reset()
            self.fault = None
            self.last_rx = 0.0
            self.source = src
        if src is not None:
            src.start()

    def snapshot(self, seconds=None):
        with self.lock:
            data = list(self.samples)
        if seconds is not None and data:
            t0 = data[-1]["t"] - seconds
            # data terurut waktu -> cari dari belakang
            i = len(data)
            while i > 0 and data[i - 1]["t"] >= t0:
                i -= 1
            data = data[i:]
        return data

    def get_messages(self):
        with self.lock:
            return list(self.messages)

    def status(self, now=None, timeout=3.0):
        now = now or time.time()
        with self.lock:
            if self.source is None:
                return "MENUNGGU"
            if self.fault:
                return "ERROR"
            if self.tracker.evac:
                return "EVAKUASI"
            if self.last_rx == 0:
                return "MENUNGGU"
            if now - self.last_rx > timeout:
                return "TERPUTUS"
            if not self.tracker.ready:
                return "KALIBRASI"
            return {0: "AMAN", 1: "SIAGA", 2: "BAHAYA"}.get(self.tracker.level, "AMAN")

    def events(self):
        with self.lock:
            return self.tracker.all_events()

    def reset_evac(self):
        with self.lock:
            self.tracker.reset_evac()


# --------------------------------------------------------------------------
# Sumber data
# --------------------------------------------------------------------------
class Source:
    name = "sumber"

    def __init__(self, mon: Monitor):
        self.mon = mon
        self._stop = threading.Event()
        self.thread = None
        self.connected = False

    def start(self):
        self.thread = threading.Thread(target=self._run_safe, daemon=True)
        self.thread.start()

    def stop(self):
        self._stop.set()
        if self.thread:
            self.thread.join(timeout=3)
        self.connected = False

    def _run_safe(self):
        try:
            self.run()
        except Exception as e:  # jangan sampai thread mati diam-diam
            self.mon.message("info", f"Sumber data berhenti: {e!r}")
            self.connected = False

    def handle_line(self, line):
        self.mon.relay(line)
        p = parse_line(line)
        if p is None:
            return
        kind, val = p
        if kind == "data":
            self.mon.push(val)
        elif kind in ("info", "error"):
            self.mon.message(kind, val, dari_alat=True)


class SerialSource(Source):
    def __init__(self, mon, port, baud=115200):
        super().__init__(mon)
        self.auto = port in (None, "", "auto")      # cari ESP32 sendiri, terus dicoba sampai dicolok
        self.port, self.baud = ("mencari…" if self.auto else port), baud
        self.name = f"ESP32 di {self.port}"
        self.no_port = False
        self.ser = None
        self._wlock = threading.Lock()

    def send(self, text):
        """Kirim perintah ke ESP32 (mis. 'P2\n'). Diam-diam gagal kalau port belum terbuka."""
        with self._wlock:
            if self.ser is not None and self.connected:
                try:
                    self.ser.write(text.encode("ascii"))
                except Exception:
                    pass

    def run(self):
        import serial  # pyserial
        while not self._stop.is_set():
            if self.auto:
                ports = list_serial_ports()
                if not ports:
                    if not self.no_port:     # tulis sekali saja, jangan tiap 2 detik
                        self.mon.message("info", "ESP32 tidak terdeteksi di laptop: colok kabel USB data / pasang driver CP210x. Terus mencari...")
                    self.no_port = True
                    self.connected = False
                    self._stop.wait(2)
                    continue
                found = guess_esp32_port(ports)
                if found is None:          # hanya ada port Bluetooth -> ESP32 belum dicolok
                    if not self.no_port:
                        self.mon.message("info", "ESP32 tidak terdeteksi (hanya ada port Bluetooth). Colok ESP32 / pasang driver CP210x...")
                    self.no_port = True
                    self.connected = False
                    self._stop.wait(2)
                    continue
                self.no_port = False
                self.port = found
                self.name = f"ESP32 di {self.port}"
            try:
                ser = serial.Serial()
                ser.port, ser.baudrate, ser.timeout = self.port, self.baud, 0.05
                ser.dtr = False   # jangan mereset / menahan ESP32 di mode boot
                ser.rts = False
                ser.open()
            except Exception as e:
                self.connected = False
                why = str(e)
                if "PermissionError" in why or "Access is denied" in why or "Akses ditolak" in why:
                    why = "port sedang dipakai program lain (Serial Monitor Arduino / Streamlit lama / tab Novakala lain)"
                elif "FileNotFoundError" in why or "could not open port" in why:
                    why = "ESP32 tidak ditemukan (cek kabel USB / nomor COM)"
                self.mon.message("info", f"Gagal membuka {self.port}: {why}. Coba lagi 3 detik...")
                self._stop.wait(3)
                continue
            self.ser = ser
            self.connected = True
            self.mon.message("info", f"Terhubung ke {self.port} @ {self.baud} baud")
            try:
                pending = b""
                while not self._stop.is_set():
                    # baca semua byte yang sudah menunggu sekaligus (readline() di Windows lambat: 1 byte per panggilan)
                    chunk = ser.read(ser.in_waiting or 1)
                    if not chunk:
                        continue
                    pending += chunk
                    *lines, pending = pending.split(b"\n")
                    for raw in lines:
                        self.handle_line(raw.decode("utf-8", "replace"))
                    if len(pending) > 4096:      # sampah tanpa baris baru
                        pending = b""
            except Exception as e:
                self.mon.message("info", f"Koneksi {self.port} terputus: {e}")
            finally:
                self.connected = False
                self.ser = None
                try:
                    ser.close()
                except Exception:
                    pass
            self._stop.wait(2)



# --------------------------------------------------------------------------
# Machine Learning: prediksi langsung (fitur HARUS sama persis dengan notebook Colab)
# --------------------------------------------------------------------------
ML_BANDS = [(0.5, 2), (2, 5), (5, 10), (10, 25)]
ML_CLASSES = ["diam", "guncang_sedang", "guncang_kuat"]   # urutan = perintah P0 / P1 / P2


def ml_window_features(acc, gyr, rate_hz=RATE_HZ):
    """acc, gyr: array (N, 3). Mengembalikan dict fitur, sama dengan window_features() di notebook."""
    import numpy as np
    acc = np.asarray(acc, float); gyr = np.asarray(gyr, float)
    dyn = acc - acc.mean(axis=0)
    mag = np.linalg.norm(dyn, axis=1)
    f = {}
    for i, ax in enumerate("xyz"):
        d = dyn[:, i]
        f[f"acc_{ax}_std"] = d.std()
        f[f"acc_{ax}_p2p"] = d.max() - d.min()
        f[f"acc_{ax}_zcr"] = np.mean(np.abs(np.diff(np.sign(d))) > 0)
        g = gyr[:, i]
        f[f"gyr_{ax}_std"] = g.std()
        f[f"gyr_{ax}_maxabs"] = np.abs(g).max()
    f["mag_mean"] = mag.mean(); f["mag_std"] = mag.std(); f["mag_max"] = mag.max()
    f["mag_rms"] = np.sqrt(np.mean(mag ** 2)); f["mag_p90"] = np.percentile(mag, 90)
    f["gyr_mag_max"] = np.linalg.norm(gyr, axis=1).max()
    spec = (np.abs(np.fft.rfft(dyn, axis=0)) ** 2).sum(axis=1)
    freqs = np.fft.rfftfreq(len(dyn), 1 / rate_hz)
    tot = spec[1:].sum() + 1e-9
    f["dom_freq"] = freqs[1:][spec[1:].argmax()] if len(spec) > 1 else 0.0
    for lo, hi in ML_BANDS:
        f[f"energi_{lo}-{hi}Hz"] = spec[(freqs >= lo) & (freqs < hi)].sum() / tot
    f["energi_total_log"] = np.log10(tot)
    return f


class MLPredictor:
    """Memuat model dari notebook (novakala_model.joblib) dan memprediksi per jendela 1 detik."""

    def __init__(self, path):
        import joblib
        b = joblib.load(path)
        self.model = b["model"]
        self.features = list(b["features"])
        self.classes = list(b.get("classes", ML_CLASSES))
        cfg = b.get("config", {})
        self.rate = int(cfg.get("RATE_HZ", RATE_HZ))
        self.win = int(round(cfg.get("WIN_S", 1.0) * self.rate))
        self.name = b.get("nama_model", type(self.model).__name__)
        self.path = str(path)

    def predict(self, samples):
        import numpy as np
        w = samples[-self.win:]
        acc = [[s["ax"], s["ay"], s["az"]] for s in w]
        gyr = [[s.get("gx", 0.0), s.get("gy", 0.0), s.get("gz", 0.0)] for s in w]
        f = ml_window_features(acc, gyr, self.rate)
        x = np.array([[f[k] for k in self.features]])
        label = str(self.model.predict(x)[0])
        probs = {}
        if hasattr(self.model, "predict_proba"):
            p = self.model.predict_proba(x)[0]
            probs = {str(c): float(v) for c, v in zip(self.model.classes_, p)}
        conf = probs.get(label, 1.0)
        return label, conf, probs

def guess_esp32_port(ports):
    """Pilih port yang paling mungkin ESP32 (chip USB CP210x / CH340 dll.), kalau tidak ada pakai COM3."""
    keys = ("CP210", "CH340", "CH341", "CH910", "CH9102", "USB-SERIAL", "USB SERIAL", "UART", "ESP32")
    for dev, desc in ports:
        if any(k in desc.upper() for k in keys):
            return dev
    # jangan pernah pilih port Bluetooth (bisa membuat program macet lama saat dibuka)
    lain = [dev for dev, desc in ports if "BLUETOOTH" not in desc.upper()]
    return lain[0] if lain else None


def downsample(data, n=500):
    """Kurangi jumlah titik untuk grafik; di tiap kelompok ambil sampel dengan getaran terbesar."""
    if len(data) <= n:
        return data
    k = math.ceil(len(data) / n)
    out = [max(data[i:i + k], key=lambda d: d["v"]) for i in range(0, len(data), k)]
    if out[-1] is not data[-1]:
        out.append(data[-1])
    return out


def list_serial_ports():
    try:
        from serial.tools import list_ports
        return [(p.device, f"{p.device} – {p.description}") for p in list_ports.comports()]
    except Exception:
        return []


# --------------------------------------------------------------------------
# Evaluasi otomatis
# --------------------------------------------------------------------------
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"]
MMI_DESC = {
    1: "tidak dirasakan", 2: "dirasakan sedikit orang yang diam", 3: "dirasakan di dalam rumah, seperti truk lewat",
    4: "dirasakan banyak orang, jendela/pintu berderik", 5: "dirasakan hampir semua orang, benda kecil jatuh",
    6: "dirasakan semua orang, plester dinding retak", 7: "kerusakan ringan-sedang pada bangunan biasa",
    8: "kerusakan berat pada bangunan biasa", 9: "kerusakan sangat berat", 10: "kerusakan total",
}


def mmi_from_pga(pga_ms2):
    """Perkiraan MMI dari percepatan puncak (Wald dkk. 1999). Sangat kasar untuk sensor meja."""
    cm = pga_ms2 * 100.0
    if cm < 1.0:
        return 1
    i = 3.66 * math.log10(cm) - 1.66
    if i < 5:
        i = 2.20 * math.log10(cm) + 1.0
    return int(max(1, min(10, round(i))))


def _median(xs):
    s = sorted(xs)
    n = len(s)
    return 0.0 if n == 0 else (s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2]))


def dominant_freq(samples):
    """Frekuensi dominan kira-kira (zero crossing) pada sumbu dengan variasi terbesar."""
    if len(samples) < RATE_HZ:
        return None
    best = None
    for k in ("ax", "ay", "az"):
        xs = [s[k] for s in samples]
        m = sum(xs) / len(xs)
        var = sum((x - m) ** 2 for x in xs) / len(xs)
        if best is None or var > best[0]:
            best = (var, [x - m for x in xs])
    var, xs = best
    if var < 0.05:
        return None
    hyst = 0.3 * math.sqrt(var)
    state, crossings = 0, 0
    for x in xs:
        if x > hyst and state <= 0:
            crossings += state < 0; state = 1
        elif x < -hyst and state >= 0:
            crossings += state > 0; state = -1
    dur = (samples[-1]["t"] - samples[0]["t"]) or len(samples) / RATE_HZ
    return crossings / 2.0 / dur if crossings else None


def evaluate(samples, events, status, red_sta=RED_STA_DEFAULT):
    vals = [s for s in samples if s.get("ready")]
    if len(vals) < 10:
        return None
    stas = [s["sta"] for s in vals]
    vs = [s["v"] for s in vals]
    t0, t1 = vals[0]["t"], vals[-1]["t"]
    peak_sta, peak_v = max(stas), max(vs)
    noise = _median(vs)
    pga = max(0.0, peak_v - 3 * noise)
    mmi = mmi_from_pga(pga)
    alarm_frac = sum(1 for s in vals if s["level"] >= 1) / len(vals)
    recent = [s["sta"] for s in vals if s["t"] >= t1 - 5]
    before = [s["sta"] for s in vals if t1 - 10 <= s["t"] < t1 - 5]
    r_mean = sum(recent) / len(recent) if recent else 0.0
    b_mean = sum(before) / len(before) if before else r_mean
    if r_mean > b_mean * 1.5 and r_mean > 0.5:
        trend = "meningkat"
    elif r_mean < b_mean * 0.67 and b_mean > 0.5:
        trend = "menurun"
    else:
        trend = "stabil"
    active = [s for s in vals if s["t"] >= t1 - 10 and s["level"] >= 1]
    freq = dominant_freq(active) if len(active) >= RATE_HZ else None
    n_events = sum(1 for e in events if (e["end"] or t1) >= t0)
    base = {"AMAN": 5, "SIAGA": 40, "BAHAYA": 75, "EVAKUASI": 95}.get(status, 0)
    risk = int(min(100, max(base, 100 * peak_sta / (2 * red_sta))))
    if risk >= 85:
        risk_txt = "sangat tinggi"
    elif risk >= 60:
        risk_txt = "tinggi"
    elif risk >= 30:
        risk_txt = "sedang"
    else:
        risk_txt = "rendah"

    lines = []
    if status in ("EVAKUASI", "BAHAYA"):
        lines.append(f"Terdeteksi guncangan kuat (puncak STA {peak_sta:.1f} m/s², batas merah {red_sta:.1f}).")
    elif status == "SIAGA":
        lines.append(f"Terdeteksi getaran sedang (puncak STA {peak_sta:.1f} m/s²).")
    else:
        lines.append(f"Kondisi tenang; getaran latar sekitar {noise:.2f} m/s².")
    lines.append(f"Percepatan puncak ±{pga:.2f} m/s² ({pga / 9.81:.2f} g); jika ini gempa sungguhan, setara MMI {ROMAN[mmi - 1]} ({MMI_DESC[mmi]}).")
    lines.append(f"Tren 5 detik terakhir: {trend}. Waktu dalam alarm: {alarm_frac * 100:.0f}% dari jendela.")
    if freq:
        lines.append(f"Frekuensi dominan ±{freq:.1f} Hz.")
    if n_events:
        lines.append(f"Jumlah kejadian getaran pada jendela ini: {n_events}.")
    if status == "AMAN" and n_events >= 3:
        lines.append("Banyak kejadian berulang — bisa getaran lokal (orang lewat, mesin). Cek pemasangan sensor.")

    return dict(window_s=t1 - t0, peak_sta=peak_sta, peak_v=peak_v, noise=noise, pga=pga, mmi=mmi,
                mmi_roman=ROMAN[mmi - 1], mmi_desc=MMI_DESC[mmi], alarm_frac=alarm_frac, trend=trend,
                freq=freq, n_events=n_events, risk=risk, risk_txt=risk_txt, lines=lines,
                actions=STATUS_INFO.get(status, {}).get("actions", []))


def build_ai_prompt(ev, events, status, location_note="", ml=None):
    payload = dict(
        status_alat=status,
        jendela_detik=round(ev["window_s"], 1),
        puncak_sta_ms2=round(ev["peak_sta"], 2),
        puncak_percepatan_ms2=round(ev["peak_v"], 2),
        getaran_latar_ms2=round(ev["noise"], 3),
        perkiraan_mmi=ev["mmi_roman"],
        tren=ev["trend"],
        frekuensi_dominan_hz=round(ev["freq"], 2) if ev["freq"] else None,
        persen_waktu_alarm=round(ev["alarm_frac"] * 100, 1),
        kejadian_terakhir=[dict(durasi_s=round(((e["end"] or time.time()) - e["start"]), 1),
                                level_maks=e["max_level"], puncak_sta=round(e["peak_sta"], 2),
                                evakuasi=e["evac"]) for e in events[-5:]],
    )
    if ml:
        payload["prediksi_model_ml"] = dict(label=ml["label"], keyakinan_persen=round(ml["conf"] * 100, 1))
    return (
        "Kamu membantu mengevaluasi data dari alat pendeteksi getaran eksperimental (ESP32 + "
        "akselerometer MPU di atas meja, BUKAN seismograf resmi). STA = rata-rata besar getaran 0,5 detik "
        "(m/s², gravitasi sudah dikurangi). Level alat: 0 aman, 1 siaga, 2 bahaya. Lampu & buzzer alat "
        "dikendalikan model machine learning (label diam / guncang_sedang / guncang_kuat).\n"
        f"Catatan lokasi: {location_note or '-'}\n\n"
        f"Data:\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n\n"
        "Tulis evaluasi singkat dalam Bahasa Indonesia (maks. 150 kata): "
        "1) apa arti data ini, 2) apakah kemungkinan gempa atau getaran lokal (orang lewat, mesin, "
        "sensor tersenggol), 3) tindakan yang disarankan sekarang. "
        "Ingatkan untuk mengecek info resmi BMKG bila diduga gempa. Jangan melebih-lebihkan."
    )


# --------------------------------------------------------------------------
# Denah evakuasi (ubah sesuai gedung Anda)
# --------------------------------------------------------------------------
BUILDING = dict(x0=0, y0=0, x1=30, y1=18)
CORRIDOR = dict(x0=0, y0=7, x1=30, y1=11)
ROOMS = {
    "Kelas A":        dict(x0=0,  y0=11, x1=10, y1=18),
    "Kelas B":        dict(x0=10, y0=11, x1=20, y1=18),
    "Lab Komputer":   dict(x0=20, y0=11, x1=30, y1=18),
    "Ruang Guru":     dict(x0=0,  y0=0,  x1=10, y1=7),
    "Perpustakaan":   dict(x0=10, y0=0,  x1=20, y1=7),
    "Toilet":         dict(x0=20, y0=0,  x1=25, y1=7),
    "Gudang":         dict(x0=25, y0=0,  x1=30, y1=7),
}
EXITS = {
    "Pintu Barat": (0, 9),
    "Pintu Timur": (30, 9),
}
ASSEMBLY = {
    "Titik Kumpul A (Lapangan)": dict(x0=-9, y0=5, x1=-3, y1=13, exit="Pintu Barat"),
    "Titik Kumpul B (Parkiran)": dict(x0=33, y0=5, x1=39, y1=13, exit="Pintu Timur"),
}
SHELTERS = [(3, 15), (7, 15), (13, 15), (17, 15), (23, 15), (27, 15), (5, 3), (15, 3)]  # meja kokoh
WINDOWS = [((1, 18), (9, 18)), ((11, 18), (19, 18)), ((21, 18), (29, 18)),
           ((1, 0), (9, 0)), ((11, 0), (19, 0))]
DEVICE_POS = (15, 9.6)
EXTRAS = {"APAR": (10, 10.4), "P3K": (20, 10.4)}


def room_center(r):
    return ((r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2)


def evac_route(room_name):
    """Jalur: tengah ruangan -> pintu ruangan -> koridor -> pintu keluar terdekat -> titik kumpul."""
    r = ROOMS[room_name]
    cx, cy = room_center(r)
    door_y = r["y0"] if r["y0"] >= CORRIDOR["y1"] else r["y1"]
    mid_y = (CORRIDOR["y0"] + CORRIDOR["y1"]) / 2
    exit_name = min(EXITS, key=lambda k: abs(EXITS[k][0] - cx))
    ex, ey = EXITS[exit_name]
    ap_name = next(k for k, a in ASSEMBLY.items() if a["exit"] == exit_name)
    a = ASSEMBLY[ap_name]
    ax, ay = room_center(a)
    pts = [(cx, cy), (cx, door_y), (cx, mid_y), (ex, ey), (ax, ay)]
    return pts, exit_name, ap_name


# --------------------------------------------------------------------------
# Info gempa BMKG & audio cadangan
# --------------------------------------------------------------------------
BMKG_URL = "https://data.bmkg.go.id/DataMKG/TEWS/autogempa.json"
BMKG_SHAKEMAP = "https://data.bmkg.go.id/DataMKG/TEWS/"


def fetch_bmkg_latest(timeout=6):
    req = urllib.request.Request(BMKG_URL, headers={"User-Agent": "Novakala-M1/0.2"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    return data.get("Infogempa", {}).get("gempa", {})


def siren_wav(seconds=3.0, rate=16000):
    """Bunyi sirene (WAV) — dipakai kalau suara pengumuman tidak bisa dibuat."""
    buf = io.BytesIO()
    frames = bytearray()
    phase = 0.0
    for i in range(int(seconds * rate)):
        t = i / rate
        f = 650 + 450 * (0.5 + 0.5 * math.sin(2 * math.pi * 0.7 * t))
        phase += 2 * math.pi * f / rate
        val = int(12000 * math.sin(phase))
        frames += val.to_bytes(2, "little", signed=True)
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


# --------------------------------------------------------------------------
# Server kecil untuk layar Novakala (novakala_live.html) di dalam / di luar Streamlit
# --------------------------------------------------------------------------
# Layar gedung berukuran tetap: halaman Novakala digambar di kanvas 1366x768 lalu diskalakan utuh
# mengikuti layar (laptop, monitor, TV) -> susunan selalu sama, tidak ada yang membesar/mengecil sendiri.
LAYAR_W, LAYAR_H = 1366, 768
LAYAR_GEDUNG_HTML = """<!DOCTYPE html>
<html lang="id"><head><meta charset="utf-8"><title>Novakala M1 – Layar Gedung</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
html,body{margin:0;height:100%%;background:#f2f2f5;overflow:hidden}
#f{position:absolute;left:0;top:0;width:%(W)dpx;height:%(H)dpx;border:0;transform-origin:0 0;background:#f2f2f5}
</style></head><body>
<iframe id="f" allow="fullscreen; autoplay"></iframe>
<script>
const W=%(W)d, H=%(H)d, f=document.getElementById("f");
const q=new URLSearchParams(location.search); q.set("kiosk","2");
f.src="/?"+q.toString();
function fit(){ const s=Math.min(innerWidth/W, innerHeight/H);
  f.style.transform="translate("+((innerWidth-W*s)/2)+"px,"+((innerHeight-H*s)/2)+"px) scale("+s+")"; }
addEventListener("resize",fit); fit();
function full(){ if(!document.fullscreenElement) document.documentElement.requestFullscreen().catch(()=>{}); }
addEventListener("message",e=>{ if(e.data==="nk-fullscreen") full(); });
addEventListener("click",full);
</script></body></html>""" % {"W": LAYAR_W, "H": LAYAR_H}


# Tampilan depan (di dalam Streamlit): tinggi kanvas dikunci 730 px lalu diskalakan mengikuti tinggi area,
# lebar menyesuaikan -> ukuran huruf & kartu tetap sama walau panel pengaturan dibuka/ditutup.
DEPAN_H = 730
DEPAN_HTML = """<!DOCTYPE html>
<html lang="id"><head><meta charset="utf-8"><title>Novakala M1</title>
<style>html,body{margin:0;height:100%%;background:#f2f2f5;overflow:hidden}
#f{position:absolute;left:0;top:0;border:0;transform-origin:0 0;background:#f2f2f5}</style></head><body>
<iframe id="f" allow="autoplay"></iframe>
<script>
const H=%(H)d, f=document.getElementById("f");
f.src="/"+location.search;
function fit(){ const s=Math.max(0.6, innerHeight/H);
  f.style.width=(innerWidth/s)+"px"; f.style.height=H+"px"; f.style.transform="scale("+s+")"; }
addEventListener("resize",fit); fit();
</script></body></html>""" % {"H": DEPAN_H}


def start_web_relay(mon: Monitor, page_path, ports=range(8502, 8511)):
    """Sajikan novakala_live.html + aliran data /stream dari Monitor. Kembalikan nomor port."""
    import queue
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    page_path = Path(page_path)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                body = page_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path in ("/layar", "/depan"):
                body = (LAYAR_GEDUNG_HTML if path == "/layar" else DEPAN_HTML).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/cmd":
                # perintah dari layar ke alat; sekarang hanya R = reset evakuasi
                from urllib.parse import urlparse, parse_qs
                c = parse_qs(urlparse(self.path).query).get("c", [""])[0]
                if c == "R" and mon.source is not None and hasattr(mon.source, "send"):
                    mon.source.send("R\n")
                self.send_response(204)
                self.end_headers()
            elif path == "/stream":
                self.stream()
            else:
                self.send_error(404)

        def stream(self):
            import socket
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # kirim langsung, jangan ditahan
            except OSError:
                pass
            q = queue.Queue(maxsize=600)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            with mon.relay_lock:
                hello = list(mon.relay_info) + list(mon.relay_recent)
                mon.relay_clients.add(q)
            try:
                self.send(hello + ["# INFO tersambung ke dashboard Streamlit Novakala"])
                while True:
                    lines = []
                    try:
                        lines.append(q.get(timeout=5))
                        time.sleep(0.03)                      # tunggu ±1-2 sampel lagi, kirim sekaligus
                        while len(lines) < 200:
                            lines.append(q.get_nowait())
                    except queue.Empty:
                        pass
                    if lines:
                        self.send(lines)
                    else:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                with mon.relay_lock:
                    mon.relay_clients.discard(q)

        def send(self, lines):
            self.wfile.write(("".join(f"data: {l}\n" for l in lines) + "\n").encode("utf-8"))
            self.wfile.flush()

    class Quiet(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, *a):
            pass

    last = None
    for port in ports:
        try:
            srv = Quiet(("0.0.0.0", port), H)
        except OSError as e:
            last = e
            continue
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return port
    raise OSError(f"Tidak ada port kosong untuk layar Novakala: {last}")


# --------------------------------------------------------------------------
# Asisten Novakala (LLM, opsional) — Google Gemini lewat REST, tanpa paket tambahan.
# Sistem peringatan TIDAK bergantung pada bagian ini.
# --------------------------------------------------------------------------
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
_gemini_model_cache = {}

LLM_SYSTEM = (
    "Kamu adalah Asisten Novakala, pembantu operator alat Novakala M1: indikator getaran eksperimental "
    "(ESP32 + sensor MPU di dalam gedung) yang memakai model machine learning untuk mengklasifikasikan "
    "getaran menjadi diam, guncang_sedang, dan guncang_kuat. Aturan wajib:\n"
    "1. Jawab dalam Bahasa Indonesia yang sederhana dan singkat.\n"
    "2. Gunakan HANYA angka dan fakta dari DATA ALAT yang diberikan. Jangan mengarang angka, waktu, atau kejadian. "
    "Jika data yang ditanyakan tidak ada, katakan terus terang bahwa datanya tidak tersedia.\n"
    "3. Novakala bukan seismograf resmi dan tidak bisa menentukan magnitudo gempa. Untuk info gempa resmi, "
    "arahkan ke BMKG.\n"
    "4. Jangan memberi instruksi keselamatan yang bertentangan dengan status alat; saat guncangan: berlindung "
    "di bawah meja, keluar gedung hanya setelah guncangan berhenti lewat jalur evakuasi.\n"
    "5. Jangan menulis nama kolom data atau kode (misalnya evakuasi_sedang_aktif, true/false); "
    "tulis dalam kalimat biasa, misalnya 'status evakuasi masih aktif'.\n"
    "6. Tulis angka desimal dengan koma (17,5 detik; 99,8%). Angka puncak sebuah kejadian selalu diambil dari puncak_sta_ms2 di kejadian_terakhir. Untuk pertanyaan 'kenapa', jelaskan alasannya memakai cara_menentukan_level dan bandingkan angka "
    "kejadian dengan getaran normal saat diam. Jika pertanyaan tidak menyebut waktu, pakai kejadian terbaru "
    "yang cocok dan sebutkan jamnya dengan pasti (jangan memakai kata 'misalnya' untuk data). "
    "Sebut satu cara yang dipakai sesuai level_ditentukan_oleh, jangan menulis 'atau'. Jika evakuasi aktif, "
    "jelaskan juga sebabnya (bahaya >= 5 detik atau STA >= 15) dan bahwa alarm tetap menyala sampai tombol reset "
    "ditekan setelah kondisi aman."
)


def _http_json(url, body=None, timeout=25):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        raise RuntimeError(f"Gemini HTTP {e.code}: {msg or e.reason}") from None
    except urllib.error.URLError as e:
        if "timed out" in str(e.reason):
            raise RuntimeError("Gemini timeout: terlalu lama menjawab") from None
        raise RuntimeError(f"Tidak bisa menghubungi Gemini (cek internet): {e.reason}") from None
    except (TimeoutError, OSError) as e:
        if "timed out" in str(e) or isinstance(e, TimeoutError):
            raise RuntimeError("Gemini timeout: terlalu lama menjawab") from None
        raise RuntimeError(f"Tidak bisa menghubungi Gemini: {e}") from None


def gemini_models(api_key):
    """Daftar model Gemini yang bisa dipakai API key ini, urut dari yang paling cocok."""
    if api_key in _gemini_model_cache:
        return _gemini_model_cache[api_key]
    res = _http_json(f"{GEMINI_BASE}/models?key={api_key}&pageSize=200")
    names = [m["name"].split("/", 1)[-1] for m in res.get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])]
    names = [n for n in names if n.startswith("gemini")
             and not any(k in n for k in ("image", "tts", "audio", "live", "embedding", "aqa", "vision", "robotics", "computer"))]
    def score(n):
        nums = [int(x) for x in re.findall(r"\d+", n.split("-")[1] if "-" in n else "")] or [0]
        unstable = any(k in n for k in ("preview", "exp", "thinking"))
        return ("flash" in n, not unstable, nums)
    names.sort(key=score, reverse=True)
    if not names:
        raise RuntimeError("API key valid, tetapi tidak ada model Gemini yang tersedia.")
    _gemini_model_cache[api_key] = names
    return names


def gemini_generate(api_key, user_text, system=LLM_SYSTEM, model=None, max_tokens=2048):
    """Coba beberapa model; kalau server sibuk (503/429) coba lagi lalu pindah ke model lain."""
    if model:
        candidates = [model]
    else:
        names = gemini_models(api_key)
        # 3 terbaru dulu, lalu versi lama / lite (biasanya lebih sepi), maksimal 10 model
        newest = names[:3]
        rest = [n for n in names[3:] if "lite" in n] + [n for n in names[3:] if "lite" not in n]
        candidates = (newest + rest)[:10]
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens,
                                 "thinkingConfig": {"thinkingBudget": 0}}}   # jawab langsung, tanpa "berpikir" lama
    last = None
    for name in candidates:
        body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
        for attempt in range(3):
            try:
                res = _http_json(f"{GEMINI_BASE}/models/{name}:generateContent?key={api_key}", body, timeout=60)
            except RuntimeError as e:
                last = e
                if "HTTP 400" in str(e) and "thinkingConfig" in body["generationConfig"]:
                    # model ini menolak pengaturan "tanpa berpikir" -> kirim ulang tanpa itu
                    body["generationConfig"].pop("thinkingConfig")
                    continue
                if "API key" in str(e) or "HTTP 401" in str(e) or "HTTP 403" in str(e):
                    raise          # API key salah / tidak diizinkan -> tampilkan
                if "HTTP 400" in str(e) or "HTTP 404" in str(e):
                    break          # model ini tidak cocok -> coba model berikutnya
                if "timeout" in str(e):
                    break          # terlalu lama -> coba model berikutnya
                busy = any(c in str(e) for c in ("HTTP 503", "HTTP 429", "HTTP 500", "overloaded", "high demand"))
                if busy and attempt == 0 and len(candidates) == 1:
                    time.sleep(1.5)
                    continue
                if busy:
                    break          # model ini sibuk -> coba model berikutnya
                raise              # error lain -> langsung tampilkan
            cands = res.get("candidates") or []
            parts = (cands[0].get("content", {}).get("parts") if cands else None) or []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            cut = bool(cands) and cands[0].get("finishReason") == "MAX_TOKENS"
            if cut and body["generationConfig"]["maxOutputTokens"] < 16384:
                # model "berpikir" dulu dan jatahnya habis -> ulangi dengan jatah lebih besar
                body["generationConfig"]["maxOutputTokens"] *= 4
                try:
                    res2 = _http_json(f"{GEMINI_BASE}/models/{name}:generateContent?key={api_key}", body, timeout=90)
                    c2 = res2.get("candidates") or []
                    p2 = (c2[0].get("content", {}).get("parts") if c2 else None) or []
                    t2 = "".join(p.get("text", "") for p in p2 if not p.get("thought")).strip()
                    if t2:
                        text, cut = t2, c2[0].get("finishReason") == "MAX_TOKENS"
                except RuntimeError:
                    pass
            if text and cut:
                text += "\n\n_(jawaban terpotong)_"
            if text:
                # simpan model yang berhasil di urutan pertama
                lst = _gemini_model_cache.get(api_key)
                if lst and name in lst:
                    lst.remove(name); lst.insert(0, name)
                return text, name
            last = RuntimeError("Gemini tidak memberi jawaban (mungkin diblokir atau kuota habis).")
            break
    raise RuntimeError(f"Semua model Gemini sedang sibuk atau gagal. Coba lagi 1 menit lagi. ({last})")


def llm_data(mon, window_s=60):
    """Ringkasan data ASLI dari alat untuk diberikan ke LLM (tanpa data pribadi)."""
    now = time.time()
    fmt = lambda t: time.strftime("%H:%M:%S", time.localtime(t))
    bulan = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus",
             "September", "Oktober", "November", "Desember"]
    def tgl(t):
        lt = time.localtime(t)
        return f"{lt.tm_mday} {bulan[lt.tm_mon - 1]} {lt.tm_year}"
    status = mon.status(now)
    ev = evaluate(mon.snapshot(window_s), mon.events(), status)
    ml = mon.ml_last if (mon.ml_last and now - mon.ml_last["t"] < 5) else None
    hist = [h for h in list(mon.ml_hist) if now - h[0] <= 600]
    counts = {c: 0 for c in ML_CLASSES}
    for h in hist:
        if 0 <= h[1] < len(ML_CLASSES):
            counts[ML_CLASSES[h[1]]] += 1
    data = {
        "tanggal_hari_ini": tgl(now),
        "jam_sekarang": fmt(now),
        "status_alat_sekarang": status,
        "evakuasi_sedang_aktif": status == "EVAKUASI",
        "sensor_error": mon.fault,
        "model_ml": mon.ml.name if mon.ml else None,
        "prediksi_ml_sekarang": (dict(kelas=ml["label"], keyakinan_persen=round(ml["conf"] * 100, 1),
                                      peluang={k: round(v * 100, 1) for k, v in ml["probs"].items()})
                                 if ml else None),
        "jumlah_prediksi_ml_10_menit_terakhir": counts if hist else None,
        "ringkasan_60_detik_terakhir": (dict(puncak_sta_ms2=round(ev["peak_sta"], 2),
                                             puncak_getaran_ms2=round(ev["peak_v"], 2),
                                             getaran_latar_ms2=round(ev["noise"], 3),
                                             tren=ev["trend"],
                                             persen_waktu_alarm=round(ev["alarm_frac"] * 100, 1),
                                             frekuensi_dominan_hz=round(ev["freq"], 2) if ev["freq"] else None)
                                        if ev else None),
        "kejadian_terakhir": [dict(tanggal=tgl(e["start"]),
                                   jam_mulai=fmt(e["start"]),
                                   jam_selesai=fmt(e["end"]) if e["end"] else "masih berlangsung",
                                   durasi_detik=round((e["end"] or now) - e["start"], 1),
                                   level_maks={1: "siaga", 2: "bahaya"}.get(e["max_level"], e["max_level"]),
                                   puncak_sta_ms2=round(e["peak_sta"], 2),
                                   memicu_evakuasi=e["evac"]) for e in mon.events()[-8:]],
        "level_ditentukan_oleh": ("model ML" if (mon.ml and getattr(mon, "ml_send", False))
                                 else "aturan cadangan STA (model ML tidak mengendalikan lampu)"),
        "cara_menentukan_level": (
            "Model ML membaca pola getaran tiap 1 detik (besar, naik-turun, dan frekuensi getaran) lalu memilih kelas: "
            "diam = aman (hijau), guncang_sedang = siaga (kuning), guncang_kuat = bahaya (merah). "
            "Keputusan diambil dari suara terbanyak 3 prediksi terakhir supaya tidak salah karena getaran sesaat. "
            f"Jika model ML tidak aktif, alat memakai aturan cadangan: bahaya bila STA >= {RED_STA_DEFAULT:g} m/s². "
            "Sebagai pembanding, saat diam getaran biasanya hanya sekitar 0,01-0,05 m/s²."),
        "catatan": "STA = rata-rata besar getaran 0,5 detik (m/s², gravitasi sudah dikurangi). "
                   "Evakuasi aktif bila bahaya >= 5 detik atau STA >= 15. "
                   "memicu_evakuasi = kejadian itu sempat memicu evakuasi; status sekarang lihat evakuasi_sedang_aktif. "
                   "Jam ditulis HH:MM:SS (24 jam), tanggal ada di kolom tanggal.",
    }
    return data


def llm_prompt_laporan(data):
    return ("Buat LAPORAN KEJADIAN singkat untuk pengelola gedung dari DATA ALAT berikut. Format:\n"
            "Ringkasan (1-2 kalimat), Rincian kejadian (poin: waktu, durasi, tingkat, puncak getaran, evakuasi), "
            "Prediksi ML, dan Saran tindak lanjut (maks. 3 poin). Jika tidak ada kejadian, katakan kondisi aman.\n"
            "Untuk puncak getaran kejadian, pakai HANYA puncak_sta_ms2 dari kejadian_terakhir "
            "(jangan pakai angka dari ringkasan_60_detik_terakhir).\n\n"
            f"DATA ALAT:\n{json.dumps(data, ensure_ascii=False, indent=2)}")


# ---------- Laporan per kejadian (disimpan ke folder, 1 file = 1 kejadian) ----------
def _event_id(ev):
    return time.strftime("%Y%m%d_%H%M%S", time.localtime(ev["start"]))


def llm_event_data(mon, ev):
    """Data SATU kejadian untuk laporan (termasuk prediksi ML selama kejadian itu)."""
    data = llm_data(mon)
    end = ev["end"] or ev.get("calm_since") or time.time()   # calm_since = guncangan sudah berhenti
    counts = {c: 0 for c in ML_CLASSES}
    for t, idx, conf in list(mon.ml_hist):
        if ev["start"] - 0.5 <= t <= end + 0.5 and 0 <= idx < len(ML_CLASSES):
            counts[ML_CLASSES[idx]] += 1
    lt = time.localtime(ev["start"])
    bulan = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus",
             "September", "Oktober", "November", "Desember"]
    data["kejadian_yang_dilaporkan"] = dict(
        tanggal=f"{lt.tm_mday} {bulan[lt.tm_mon - 1]} {lt.tm_year}",
        jam_mulai=time.strftime("%H:%M:%S", lt),
        jam_selesai=(time.strftime("%H:%M:%S", time.localtime(end))
                     if (ev["end"] or ev.get("calm_since")) else "masih berlangsung"),
        durasi_detik=round(end - ev["start"], 1),
        level_maks={1: "siaga", 2: "bahaya"}.get(ev["max_level"], ev["max_level"]),
        puncak_sta_ms2=round(ev["peak_sta"], 2),
        memicu_evakuasi=ev["evac"],
        prediksi_ml_selama_kejadian=counts if sum(counts.values()) else None,
    )
    data.pop("kejadian_terakhir", None)
    data.pop("ringkasan_60_detik_terakhir", None)
    return data


def llm_prompt_laporan_event(data):
    return ("Buat LAPORAN KEJADIAN singkat untuk pengelola gedung tentang SATU kejadian, yaitu "
            "kejadian_yang_dilaporkan pada DATA ALAT. Format:\n"
            "Ringkasan (1-2 kalimat), Rincian kejadian (poin: waktu, durasi, tingkat, puncak getaran, evakuasi), "
            "Prediksi ML selama kejadian (sebutkan kelas yang paling sering diprediksi), "
            "dan Saran tindak lanjut (maks. 3 poin). Puncak getaran = puncak_sta_ms2 kejadian itu.\n\n"
            f"DATA ALAT:\n{json.dumps(data, ensure_ascii=False, indent=2)}")


class ReportStore:
    """Simpan laporan AI per kejadian ke folder laporan_kejadian/ (file .md)."""

    def __init__(self, folder):
        from pathlib import Path
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.key = None            # API key hanya di memori, tidak ditulis ke file
        self.auto = True
        self.busy = set()
        self.failed = {}           # id -> (waktu gagal, pesan)
        self.lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True).start()

    def path(self, ev):
        return self.dir / f"kejadian_{_event_id(ev)}.md"

    MARK_SEMENTARA = "<!-- sementara -->"
    MIN_SECONDS = 2.0          # getaran < 2 detik (mis. meja tersenggol) tidak dibuatkan laporan otomatis

    def has(self, ev):
        f = self.path(ev)
        if not f.exists():
            return False
        try:   # laporan yang dibuat saat kejadian belum selesai dibuat ulang setelah selesai
            return self.MARK_SEMENTARA not in f.read_text(encoding="utf-8")
        except OSError:
            return True

    def list(self):
        out = []
        for f in sorted(self.dir.glob("kejadian_*.md"), reverse=True):
            try:
                out.append((f.name, f.read_text(encoding="utf-8")))
            except OSError:
                pass
        return out

    def make(self, mon, ev, key=None):
        key = key or self.key
        eid = _event_id(ev)
        with self.lock:
            if eid in self.busy:
                return None
            self.busy.add(eid)
        try:
            data = llm_event_data(mon, ev)
            text, model = gemini_generate(key, llm_prompt_laporan_event(data))
            k = data["kejadian_yang_dilaporkan"]
            dur = f"{k['durasi_detik']:.1f}".replace(".", ",")
            head = (f"# Kejadian {k['tanggal']} pukul {k['jam_mulai']} ({k['level_maks']}, {dur} detik)\n\n"
                    f"_Dibuat {time.strftime('%d-%m-%Y %H:%M:%S')} oleh asisten AI ({model}) dari data alat "
                    "Novakala M1. Periksa kembali. Info gempa resmi: BMKG._\n\n")
            mark = "" if ev["end"] else ("\n\n_Catatan: laporan sementara, dibuat sebelum kejadian dinyatakan "
                                         "selesai; akan diperbarui otomatis._\n" + self.MARK_SEMENTARA)
            self.path(ev).write_text(head + text.strip() + mark + "\n", encoding="utf-8")
            self.failed.pop(eid, None)
            return self.path(ev)
        except Exception as e:
            self.failed[eid] = (time.time(), str(e))
            raise
        finally:
            with self.lock:
                self.busy.discard(eid)

    def pending(self, mon):
        """Kejadian yang sudah selesai tapi belum punya laporan."""
        return [e for e in mon.events() if e["end"] and not self.has(e)
                and (e["end"] - e["start"] >= self.MIN_SECONDS or e["evac"])]

    def _loop(self):
        while True:
            time.sleep(3)
            mon = getattr(self, "mon", None)
            if not (self.auto and self.key and mon):
                continue
            for ev in self.pending(mon):
                if time.time() - ev["end"] < 3:          # tunggu ML selesai mencatat
                    continue
                f = self.failed.get(_event_id(ev))
                if f and time.time() - f[0] < 60:         # gagal (server sibuk): coba lagi 1 menit kemudian
                    continue
                try:
                    self.make(mon, ev)
                except Exception:
                    pass


def llm_prompt_tanya(data, question):
    return (f"DATA ALAT:\n{json.dumps(data, ensure_ascii=False, indent=2)}\n\n"
            f"PERTANYAAN PENGGUNA: {question}\n\nJawab maksimal 120 kata berdasarkan data di atas.")
