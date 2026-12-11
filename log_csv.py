"""Rekam data Novakala M1 dari ESP32 ke CSV + Excel, dengan LABEL OTOMATIS.

Pakai (tutup Serial Monitor Arduino IDE dulu):
    python log_csv.py COM3
    python log_csv.py COM3 --catatan "meja kelas, lantai 1"
    python log_csv.py COM3 --menit 10

Berhenti kapan saja dengan Ctrl+C. Hasil tersimpan di folder "dataset":
    novakala_<tanggal>_<jam>.csv   -> data mentah (untuk Python / dataset)
    novakala_<tanggal>_<jam>.xlsx  -> versi Excel yang sudah rapi + sheet Ringkasan

Label otomatis tiap baris (sama dengan 3 lampu alat):
    diam            lampu HIJAU  (level 0)
    guncang_sedang  lampu KUNING (level 1)
    guncang_kuat    lampu MERAH  (level 2)
Data saat alat masih kalibrasi (±10 detik pertama) tidak direkam.
"""
import argparse
import csv
import sys
import time
from datetime import datetime
from pathlib import Path

FIELDS = ["seq", "uptime_us", "ax_ms2", "ay_ms2", "az_ms2", "vibration_ms2", "sta", "lta", "ratio",
          "sensitivity_pct", "level", "ready", "muted", "missed", "gx_dps", "gy_dps", "gz_dps"]
N_BASE = 14   # firmware lama mengirim 14 kolom (tanpa gyro), v0.1.4+ mengirim 17
EXTRA = ["status", "label", "kejadian_ke", "catatan"]
HEADER = ["waktu_pc"] + FIELDS + EXTRA
I_STA, I_LEVEL, I_READY, I_MISSED = FIELDS.index("sta"), FIELDS.index("level"), FIELDS.index("ready"), FIELDS.index("missed")

LABEL_COLORS = {"diam": "DCFCE7", "guncang_sedang": "FEF08A", "guncang_kuat": "FCA5A5"}


def auto_label(level):
    """Label = lampu alat: hijau / kuning / merah."""
    if level >= 2:
        return "BAHAYA", "guncang_kuat"
    if level == 1:
        return "SIAGA", "guncang_sedang"
    return "AMAN", "diam"


def save_excel(csv_path, events, counts, rate_hz=50):
    """Buat salinan .xlsx yang rapi: angka sebagai angka, judul tebal & dibekukan, filter, warna label."""
    try:
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
        from openpyxl.styles import Font, PatternFill
    except ImportError:
        print("(openpyxl belum terpasang, file Excel tidak dibuat. Jalankan: pip install openpyxl)")
        return None
    xlsx_path = csv_path.with_suffix(".xlsx")
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Data")
    ws.freeze_panes = "A2"
    widths = {"A": 24, "S": 11, "T": 18, "U": 12, "V": 22}
    for col, wdt in widths.items():
        ws.column_dimensions[col].width = wdt
    bold = Font(bold=True)
    fills = {k: PatternFill("solid", fgColor=v) for k, v in LABEL_COLORS.items()}
    header_cells = []
    for h in HEADER:
        c = WriteOnlyCell(ws, value=h)
        c.font = bold
        header_cells.append(c)
    ws.append(header_cells)
    n = 0
    label_idx = HEADER.index("label")
    with open(csv_path, newline="", encoding="utf-8") as f:
        r = csv.reader(f)
        next(r)
        for row in r:
            if n >= 1_048_000:       # batas baris Excel
                print("(Data terlalu panjang untuk Excel; sisanya hanya ada di file CSV)")
                break
            out = [row[0]]
            for i, v in enumerate(row[1:1 + len(FIELDS)]):
                try:
                    out.append(float(v) if "." in v else int(v))
                except ValueError:
                    out.append(v)
            out += [row[len(FIELDS) + 1], None, row[len(FIELDS) + 3], row[len(FIELDS) + 4]]
            lab = WriteOnlyCell(ws, value=row[label_idx])
            if row[label_idx] in fills:
                lab.fill = fills[row[label_idx]]
            out[label_idx] = lab
            k = out[label_idx + 1]
            out[label_idx + 1] = int(k) if k else None
            ws.append(out)
            n += 1
    ws.auto_filter.ref = f"A1:V{n + 1}"

    s = wb.create_sheet("Ringkasan")
    s.column_dimensions["A"].width = 22
    s.column_dimensions["B"].width = 22
    s.append([WriteOnlyCell(s, value="Label"), WriteOnlyCell(s, value="Jumlah baris"),
              WriteOnlyCell(s, value="Durasi (detik)")])
    for lab_name in LABEL_COLORS:
        c = WriteOnlyCell(s, value=lab_name)
        c.fill = fills[lab_name]
        s.append([c, counts.get(lab_name, 0), round(counts.get(lab_name, 0) / rate_hz, 1)])
    s.append([])
    s.append([WriteOnlyCell(s, value="Kejadian guncangan")])
    s.append(["kejadian_ke", "mulai", "selesai", "durasi (detik)", "level maks", "puncak STA (m/s²)"])
    for e in events:
        s.append([e["no"], e["mulai"], e["selesai"] or "(belum selesai)", e["durasi"],
                  {1: "kuning", 2: "MERAH"}.get(e["level_maks"], e["level_maks"]), round(e["puncak_sta"], 3)])
    wb.save(xlsx_path)
    return xlsx_path


def main():
    ap = argparse.ArgumentParser(description="Rekam data Novakala M1 ke CSV + Excel dengan label otomatis")
    ap.add_argument("port", nargs="?", default="COM3", help="port serial, mis. COM3")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--catatan", "--label", dest="catatan", default="",
                    help="catatan bebas untuk seluruh rekaman, mis. lokasi alat")
    ap.add_argument("--menit", type=float, default=0, help="berhenti otomatis setelah N menit (0 = tanpa batas)")
    ap.add_argument("--folder", default="dataset")
    ap.add_argument("--tanpa-excel", action="store_true", help="jangan buat file .xlsx")
    args = ap.parse_args()

    try:
        import serial
    except ImportError:
        sys.exit("pyserial belum terpasang. Jalankan: pip install pyserial")

    out_dir = Path(args.folder)
    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"novakala_{datetime.now():%Y%m%d_%H%M%S}.csv"

    ser = serial.Serial()
    ser.port, ser.baudrate, ser.timeout = args.port, args.baud, 1
    ser.dtr = False   # jangan mereset ESP32 saat port dibuka
    ser.rts = False
    try:
        ser.open()
    except Exception as e:
        sys.exit(f"Gagal membuka {args.port}: {e}\n"
                 "Pastikan Serial Monitor Arduino IDE / dashboard Streamlit sudah ditutup.")

    print(f"Merekam dari {args.port} ke {path}")
    print("Label dibuat otomatis dari guncangan. Tekan Ctrl+C untuk berhenti.\n")
    t_start = t_print = time.time()
    rows = skipped = calib = 0
    counts = {}
    events, cur = [], None
    last_label = None
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        try:
            while True:
                if args.menit and time.time() - t_start >= args.menit * 60:
                    break
                line = ser.readline().decode("utf-8", "replace").strip()
                if not line:
                    continue
                if line.startswith("#"):
                    print(f"\n[alat] {line}")
                    continue
                parts = line.split(",")
                if len(parts) not in (N_BASE, len(FIELDS)) or parts[0] == "seq":
                    skipped += 1
                    continue
                try:
                    nums = [float(p) for p in parts]
                except ValueError:
                    skipped += 1
                    continue
                parts += [""] * (len(FIELDS) - len(parts))   # firmware lama: kolom gyro kosong
                stamp = datetime.now().isoformat(sep=" ", timespec="milliseconds")
                ready, level, sta = int(nums[I_READY]), int(nums[I_LEVEL]), nums[I_STA]
                if not ready:                      # masih kalibrasi -> tidak direkam
                    calib += 1
                    if calib == 1:
                        print("Alat sedang kalibrasi, data belum direkam (biarkan sensor diam ±10 detik)...")
                    continue
                status, label = auto_label(level)

                # nomori setiap kejadian guncangan (dari lampu kuning/merah menyala sampai kembali hijau)
                if ready and level >= 1:
                    if cur is None:
                        cur = dict(no=len(events) + 1, mulai=stamp, selesai=None, t0=time.time(),
                                   durasi=0.0, level_maks=level, puncak_sta=sta)
                        events.append(cur)
                        print(f"\n>>> Kejadian #{cur['no']} dimulai ({label})")
                    cur["level_maks"] = max(cur["level_maks"], level)
                    cur["puncak_sta"] = max(cur["puncak_sta"], sta)
                    cur["durasi"] = round(time.time() - cur["t0"], 1)
                    event_no = cur["no"]
                else:
                    if cur is not None:
                        cur["selesai"] = stamp
                        print(f"\n<<< Kejadian #{cur['no']} selesai: {cur['durasi']} s, "
                              f"level maks {cur['level_maks']}, puncak STA {cur['puncak_sta']:.2f}")
                        cur = None
                    event_no = ""

                w.writerow([stamp] + parts + [status, label, event_no, args.catatan])
                rows += 1
                counts[label] = counts.get(label, 0) + 1
                now = time.time()
                if now - t_print >= 0.5 or label != last_label:
                    f.flush()
                    t_print = now
                    print(f"\r{rows:>7} baris | {now - t_start:6.0f} s | STA {sta:6.2f} | {label:<15}| "
                          f"hilang {parts[I_MISSED]}   ", end="", flush=True)
                last_label = label
        except KeyboardInterrupt:
            pass
        finally:
            ser.close()

    print(f"\n\nSelesai. {rows} baris tersimpan di {path.resolve()}  ({skipped} baris non-data, {calib} baris kalibrasi dilewati)")
    for lab_name in LABEL_COLORS:
        if counts.get(lab_name):
            print(f"  {lab_name:<17} {counts[lab_name]:>7} baris  (±{counts[lab_name] / 50:.0f} detik)")
    print(f"  Jumlah kejadian guncangan: {len(events)}")
    if not args.tanpa_excel and rows:
        print("Membuat file Excel...")
        x = save_excel(path, events, counts)
        if x:
            print(f"File Excel: {x.resolve()}")


if __name__ == "__main__":
    main()
