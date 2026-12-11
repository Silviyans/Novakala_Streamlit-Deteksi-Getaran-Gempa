"""Novakala M1 - server jaringan: 1 ESP32 (USB) -> banyak layar lewat WiFi.

Laptop yang tersambung ke ESP32 menjalankan file ini. Layar lain (laptop, TV, HP)
yang terhubung ke WiFi yang sama cukup membuka alamat yang dicetak di layar, misalnya:
    http://192.168.1.5:8000/?ruang=Kelas%20A

Pakai (tutup Arduino IDE, Streamlit, log_csv.py, dan tab novakala_live.html lokal dulu):
    python novakala_server.py            (ESP32 dicari otomatis)
    python novakala_server.py COM5       (kalau mau menentukan port sendiri)

Hanya butuh pyserial (sudah terpasang). Berhenti dengan Ctrl+C.
"""
import argparse
import functools
import collections
import json
import queue
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

print = functools.partial(print, flush=True)   # tampilkan log langsung
HERE = Path(__file__).parent
PAGE = HERE / "novakala_live.html"
ROOMS = ["Kelas A", "Kelas B", "Lab Komputer", "Ruang Guru", "Perpustakaan", "Toilet", "Gudang"]

clients = set()                       # antrean per layar yang tersambung
clients_lock = threading.Lock()
recent = collections.deque(maxlen=50 * 8)   # 8 detik data terakhir untuk layar yang baru masuk
recent_info = collections.deque(maxlen=20)  # pesan '#' terakhir dari alat
state = {"serial": False, "port": "", "lines": 0, "started": time.time()}


def broadcast(lines):
    payload = "\n".join(lines)
    with clients_lock:
        dead = []
        for q in clients:
            try:
                q.put_nowait(payload)
            except queue.Full:            # layar terlalu lambat -> lepas
                dead.append(q)
        for q in dead:
            clients.discard(q)


ESP_KEYS = ("CP210", "CH340", "CH341", "CH910", "CH9102", "USB-SERIAL", "USB SERIAL", "UART", "ESP32")


def list_ports():
    try:
        from serial.tools import list_ports as lp
        return [(p.device, p.description or "") for p in lp.comports()]
    except Exception:
        return []


def find_esp32():
    ports = list_ports()
    for dev, desc in ports:
        if any(k in desc.upper() for k in ESP_KEYS):
            return dev
    return ports[0][0] if len(ports) == 1 else None


def serial_reader(port_arg, baud, stop):
    import serial
    last_hint = 0
    while not stop.is_set():
        port = find_esp32() if port_arg.lower() == "auto" else port_arg
        if port is None:
            if time.time() - last_hint > 15:
                ports = list_ports()
                print("[serial] ESP32 belum ditemukan. Colok ESP32 lewat USB (pakai kabel data)."
                      + ("" if not ports else "  Port yang ada: " + ", ".join(f"{d} ({x})" for d, x in ports)))
                last_hint = time.time()
            stop.wait(2)
            continue
        state["port"] = port
        try:
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = port, baud, 0.1
            ser.dtr = False
            ser.rts = False
            ser.open()
        except Exception as e:
            state["serial"] = False
            if time.time() - last_hint > 15:
                ports = list_ports()
                if "FileNotFound" in str(e) or "cannot find" in str(e):
                    why = f"{port} tidak ada. ESP32 belum dicolok atau nomor COM-nya beda."
                else:
                    why = f"{port} sedang dipakai program lain (tutup Arduino IDE / Streamlit / log_csv.py / tab browser)."
                print(f"[serial] {why}"
                      + ("  Port yang ada sekarang: " + ", ".join(f"{d} ({x})" for d, x in ports) if ports
                         else "  Tidak ada port COM sama sekali -> colok ESP32 dengan kabel data."))
                last_hint = time.time()
            stop.wait(3)
            continue
        state["serial"] = True
        print(f"[serial] terhubung ke {port} @ {baud}")
        pending, last_flush, buf = [], time.time(), b""
        try:
            while not stop.is_set():
                chunk = ser.read(4096)
                if chunk:
                    buf += chunk
                    *full, buf = buf.split(b"\n")
                    for raw in full:
                        line = raw.decode("utf-8", "replace").strip()
                        if not line:
                            continue
                        if line.startswith("#"):
                            recent_info.append(line)
                            print(f"[alat] {line}")
                        else:
                            recent.append(line)
                        pending.append(line)
                        state["lines"] += 1
                now = time.time()
                if pending and now - last_flush >= 0.05:      # kirim ±20x per detik
                    broadcast(pending)
                    pending, last_flush = [], now
        except Exception as e:
            print(f"[serial] koneksi terputus: {e}")
        finally:
            state["serial"] = False
            try:
                ser.close()
            except Exception:
                pass
        broadcast(["# INFO server: ESP32 terputus, mencoba menyambung lagi..."])
        stop.wait(2)


class Handler(BaseHTTPRequestHandler):
    server_version = "Novakala/1.0"

    def log_message(self, fmt, *args):  # jangan banjiri layar
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            body = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/stream":
            self.stream()
        elif path == "/info":
            with clients_lock:
                n = len(clients)
            body = json.dumps(dict(state, clients=n)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def stream(self):
        q = queue.Queue(maxsize=400)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            hello = list(recent_info) + list(recent) + [
                "# INFO server: tersambung" + ("" if state["serial"] else " (ESP32 belum tersambung ke server)")]
            self.send_event(hello)
            with clients_lock:
                clients.add(q)
            print(f"[layar] tersambung: {self.client_address[0]}  (total {len(clients)})")
            while True:
                try:
                    payload = q.get(timeout=5)
                    self.send_event(payload.split("\n"))
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")   # jaga koneksi tetap hidup
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            with clients_lock:
                clients.discard(q)
            print(f"[layar] terputus: {self.client_address[0]}  (total {len(clients)})")

    def send_event(self, lines):
        data = "".join(f"data: {l}\n" for l in lines) + "\n"
        self.wfile.write(data.encode("utf-8"))
        self.wfile.flush()


def lan_ips():
    """IP utama (yang dipakai ke internet/WiFi) di urutan pertama; adapter virtual di belakang."""
    main_ip = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))          # tidak benar-benar mengirim data
        main_ip = s.getsockname()[0]
        s.close()
    except Exception:
        pass
    others = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            others.add(info[4][0])
    except Exception:
        pass
    others.discard(main_ip)
    others = sorted(ip for ip in others if not ip.startswith("127."))
    return ([main_ip] if main_ip else []) + others


def ip_note(ip):
    if ip.startswith("192.168.56."):
        return "  (VirtualBox - BUKAN WiFi, jangan dipakai)"
    if ip.startswith("172.") and ip.split(".")[1].isdigit() and 16 <= int(ip.split(".")[1]) <= 31:
        return "  (kemungkinan adapter virtual/WSL)"
    return ""


def main():
    ap = argparse.ArgumentParser(description="Server jaringan Novakala M1")
    ap.add_argument("port", nargs="?", default="auto", help="port serial ESP32, mis. COM3 (default: cari otomatis)")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--http", type=int, default=8000, help="port web (default 8000)")
    args = ap.parse_args()
    if not PAGE.exists():
        sys.exit(f"File {PAGE.name} tidak ditemukan. Taruh novakala_server.py di folder yang sama dengan {PAGE.name}.")
    try:
        import serial  # noqa: F401
    except ImportError:
        sys.exit("pyserial belum terpasang. Jalankan: pip install pyserial")

    state["port"] = args.port
    stop = threading.Event()
    threading.Thread(target=serial_reader, args=(args.port, args.baud, stop), daemon=True).start()
    class QuietServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            err = sys.exc_info()[1]
            if isinstance(err, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
                return   # layar ditutup / refresh: normal, tidak perlu ditampilkan
            super().handle_error(request, client_address)

    try:
        srv = QuietServer(("0.0.0.0", args.http), Handler)
    except OSError:
        stop.set()
        sys.exit(f"Port web {args.http} sudah dipakai (mungkin server Novakala sudah jalan di jendela lain).\n"
                 f"Tutup server yang lama, atau pakai port lain: python novakala_server.py {args.port} --http 8080")
    srv.daemon_threads = True

    ips = lan_ips() or ["<IP-laptop-ini>"]
    print("=" * 70)
    print(" Novakala M1 - server jaringan berjalan")
    print(f" Di laptop ini  : http://localhost:{args.http}/")
    for i, ip in enumerate(ips):
        tag = "  <-- pakai yang ini" if i == 0 and not ip_note(ip) else ip_note(ip)
        print(f" Dari layar lain: http://{ip}:{args.http}/{tag}")
    print(" (Kalau ragu, ketik 'ipconfig' di cmd lain dan lihat IPv4 Address di bagian Wi-Fi.)")
    print("\n Alamat per ruangan (buka di layar yang dipasang di ruangan itu):")
    ip = ips[0]
    for r in ROOMS:
        print(f"   {r:<14} http://{ip}:{args.http}/?ruang={quote(r)}")
    print("\n Kalau Windows bertanya soal firewall, pilih 'Allow' / 'Izinkan' (jaringan Private).")
    print(" Tekan Ctrl+C untuk berhenti.")
    print("=" * 70)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        srv.server_close()
        print("\nServer berhenti.")


if __name__ == "__main__":
    main()
