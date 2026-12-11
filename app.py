"""Novakala M1 – Dashboard Streamlit (tampilan Layar Novakala).

Jalankan:  streamlit run app.py
- ESP32 disambung otomatis (port CP210x/CH340, atau COM3).
- Model ML (novakala_model.joblib di folder ini) dimuat otomatis; lampu & buzzer mengikuti prediksi model.
- Pengaturan (port, model, mode ML) ada di sidebar: klik tanda » di kiri atas.
Alat eksperimental – BUKAN sistem peringatan dini gempa resmi. Info resmi: BMKG.
"""
import os
import time
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

import core

APP_DIR = Path(__file__).parent
MODEL_PATH = APP_DIR / "novakala_model.joblib"

st.set_page_config(page_title="Novakala M1 – Monitor Gempa", page_icon="🌏",
                   layout="wide", initial_sidebar_state="collapsed")


@st.cache_resource
def get_monitor():
    return core.Monitor()


mon = get_monitor()
ss = st.session_state


@st.cache_resource
def get_reports():
    r = core.ReportStore(APP_DIR / "laporan_kejadian")
    r.mon = mon
    return r


reports = get_reports()


@st.cache_resource
def get_layar_port():
    return core.start_web_relay(mon, APP_DIR / "novakala_live.html")


@st.cache_data(ttl=5, show_spinner=False)
def daftar_port():
    """Mencari port USB lambat di Windows -> simpan hasilnya 5 detik."""
    return core.list_serial_ports()


def _muat_model_belakang():
    try:
        mon.load_model(MODEL_PATH)
    except Exception as e:
        mon.ml_load_err = str(e)
    finally:
        mon.ml_loading = False


# ---- sambung ESP32 & muat model otomatis (sekali, tanpa menahan halaman) ----
if mon.source is None and not getattr(mon, "auto_tried", False):
    mon.auto_tried = True
    mon.set_source(core.SerialSource(mon, "auto", 115200))
if (mon.ml is None and MODEL_PATH.exists() and not getattr(mon, "ml_loading", False)
        and not getattr(mon, "ml_load_err", None)):
    import threading
    mon.ml_loading = True
    threading.Thread(target=_muat_model_belakang, daemon=True).start()
if getattr(mon, "ml_load_err", None) and not ss.get("ml_load_err"):
    ss.ml_load_err = mon.ml_load_err

# ---- tampilan: layar penuh, tanpa hiasan Streamlit ----
st.markdown("""
<style>
/* Layar Novakala ditempel tetap memenuhi jendela (tidak tergantung susunan / versi Streamlit).
   Header tipis di atas berisi tombol » untuk membuka Pengaturan. */
header[data-testid="stHeader"]{height:2.6rem !important;min-height:2.6rem !important;background:#f2f2f5 !important}
[data-testid="stDecoration"], footer{display:none !important}
iframe[title="streamlit_components.v1.iframe"], iframe[title="streamlit_components.v1.html"], [data-testid="stIFrame"], .stIFrame, iframe[src*="/depan"], iframe[srcdoc]{
  position:fixed !important;top:2.6rem !important;left:0 !important;right:0 !important;
  width:100vw !important;height:calc(100vh - 2.6rem) !important;border:0 !important;z-index:1 !important;display:block}
section[data-testid="stSidebar"]{z-index:1000 !important;position:relative}
[data-testid="stMain"], .main{overflow:hidden !important}
.block-container, [data-testid="stMainBlockContainer"]{padding:0 !important;max-width:100% !important}
</style>
""", unsafe_allow_html=True)

try:
    LAYAR_PORT = get_layar_port()
except Exception as e:
    st.error(f"Layar Novakala tidak bisa dijalankan: {e}")
    st.stop()

try:
    host = (st.context.headers.get("Host") or "localhost").split(":")[0]
except Exception:
    host = "localhost"
URL = f"http://{host}:{LAYAR_PORT}/"

if host in ("localhost", "127.0.0.1"):
    components.iframe(URL + "depan", height=800, scrolling=False)
else:
    html_content = (APP_DIR / "novakala_live.html").read_text(encoding="utf-8")
    components.html(html_content, height=800, scrolling=False)

# ---- sidebar: pengaturan (tersembunyi, buka dengan tanda » di kiri atas) ----
with st.sidebar:
    st.markdown("""
<style>
section[data-testid="stSidebar"]{background:#f7f7fa;border-right:1px solid #e3e3ea}
section[data-testid="stSidebar"][aria-expanded="true"]{min-width:320px}
section[data-testid="stSidebar"] [data-testid="stVerticalBlock"]{gap:1rem !important}
/* jarak antar-elemen, berlaku di semua versi Streamlit */
section[data-testid="stSidebar"] .stCheckbox, section[data-testid="stSidebar"] [data-testid="stCheckbox"],
section[data-testid="stSidebar"] .stToggle{margin:.2rem 0 1.1rem 0 !important}
section[data-testid="stSidebar"] [data-testid="stExpander"]{margin:0 0 .8rem 0 !important}
section[data-testid="stSidebar"] [data-testid="stExpander"] summary{padding:.75rem .9rem !important}
section[data-testid="stSidebar"] .stButton{margin:.3rem 0 !important}
section[data-testid="stSidebar"] [data-testid="stSidebarUserContent"]{padding:1rem 1.1rem 2rem !important}
section[data-testid="stSidebar"] [data-testid="stExpander"] [data-testid="stVerticalBlock"]{gap:.6rem !important}
section[data-testid="stSidebar"] [data-testid="stExpanderDetails"]{padding:.4rem .9rem .9rem !important}
.nk-h,.nk-c,.nk-c *,section[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p,
section[data-testid="stSidebar"] [data-testid="stWidgetLabel"] p,
section[data-testid="stSidebar"] [data-testid="stExpander"] summary p,
section[data-testid="stSidebar"] .stButton button p{font-family:'Plus Jakarta Sans','Segoe UI',sans-serif}
section[data-testid="stSidebar"] [data-testid="stSidebarUserContent"]{padding-top:.6rem}
.nk-h{font-size:1.15rem;font-weight:800;color:#1f1f33;margin:0 0 1rem;display:flex;align-items:center;gap:.5rem}
.nk-c{background:#fff;border-radius:16px;padding:.9rem 1rem;margin:0 0 1rem 0 !important;border:1px solid #ececf2}
.nk-l{font-size:.72rem;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:#8a8aa0;margin-bottom:.3rem}
.nk-v{font-size:.98rem;font-weight:700;color:#1f1f33;display:flex;align-items:center;gap:.5rem}
.nk-d{width:.6rem;height:.6rem;border-radius:50%;display:inline-block;flex:0 0 auto}
.nk-s{font-size:.78rem;color:#7a7a90;margin-top:.2rem;line-height:1.35}
section[data-testid="stSidebar"] [data-testid="stExpander"]{background:#fff;border-radius:14px;border:1px solid #ececf2}
section[data-testid="stSidebar"] [data-testid="stExpander"] details{border:none}
section[data-testid="stSidebar"] .stButton button{border-radius:12px;font-weight:600}
</style>
<div class="nk-h">⚙️ Pengaturan</div>
""", unsafe_allow_html=True)

    def kartu(label, value, color, sub=""):
        st.markdown(f'<div class="nk-c"><div class="nk-l">{label}</div>'
                    f'<div class="nk-v"><span class="nk-d" style="background:{color}"></span>{value}</div>'
                    + (f'<div class="nk-s">{sub}</div>' if sub else "") + "</div>", unsafe_allow_html=True)

    # ---- ESP32 ----
    src = mon.source
    if src is not None and src.connected and time.time() - mon.last_rx < 3:
        kartu("ESP32", f"Terhubung · {src.port}", "#3f9f74")
    elif src is not None and getattr(src, "no_port", False):
        kartu("ESP32", "Tidak terdeteksi di laptop", "#c8574a",
              "Colok ESP32 pakai kabel USB <b>data</b>. Kalau tetap tidak muncul, pasang driver "
              "<b>CP210x</b> (Silicon Labs). Novakala akan tersambung sendiri begitu ESP32 terbaca.")
    elif src is not None:
        kartu("ESP32", f"Belum ada data · {src.port}", "#e3a84a",
              "Tutup Serial Monitor Arduino / tab Novakala lain, lalu klik Hubungkan.")
    else:
        kartu("ESP32", "Tidak terhubung", "#b0b0c0")

    # ---- Model ML ----
    if mon.ml is not None:
        kartu("Model ML", mon.ml.name, "#8b7cf6",
              "Lampu & buzzer mengikuti prediksi model." if mon.ml_send else "Hanya ditampilkan · lampu pakai aturan STA/LTA.")
        mon.ml_send = st.toggle("Lampu & buzzer ikut ML", value=mon.ml_send,
                                help="Mati = alat memakai aturan STA/LTA (cadangan) setelah ±2 detik.")
    elif ss.get("ml_load_err"):
        kartu("Model ML", "Gagal dimuat", "#c8574a",
              "Versi scikit-learn laptop beda dengan Colab. Jalankan: pip install scikit-learn==&lt;versi Colab&gt; joblib")
        if st.button("🔁 Coba muat lagi", use_container_width=True):
            ss.ml_load_err = None
            mon.ml_load_err = None
            st.rerun()
    elif getattr(mon, "ml_loading", False):
        kartu("Model ML", "Sedang dimuat…", "#e3a84a", "Beberapa detik saat pertama dibuka.")
    else:
        kartu("Model ML", "Belum ada model", "#b0b0c0", "Lampu memakai aturan STA/LTA.")

    with st.expander("🔌 Ganti port ESP32"):
        ports = daftar_port()
        options = ["auto"] + [p[0] for p in ports]
        current = "auto" if (mon.source is None or getattr(mon.source, "auto", False)) else mon.source.port
        if current not in options:
            options.append(current)
        labels = {p[0]: p[1] for p in ports}
        labels["auto"] = "Otomatis (cari ESP32 sendiri)"
        port = st.selectbox("Port", options, index=options.index(current), format_func=lambda p: labels.get(p, p),
                            label_visibility="collapsed")
        if st.button("🔌 Hubungkan", use_container_width=True):
            mon.set_source(core.SerialSource(mon, port, 115200))
            st.rerun()
        if st.button("Putuskan", use_container_width=True):
            mon.set_source(None)
            st.rerun()

    with st.expander("🧠 Ganti model ML"):
        up = st.file_uploader("File novakala_model.joblib dari Colab", type=["joblib"], label_visibility="collapsed")
        if up is not None and ss.get("ml_upload_name") != (up.name, up.size):
            MODEL_PATH.write_bytes(up.getvalue())
            ss.ml_upload_name = (up.name, up.size)
            ss.ml_load_err = None
            try:
                mon.load_model(MODEL_PATH)
            except Exception as e:
                ss.ml_load_err = str(e)
            st.rerun()

    with st.expander("🖥️ Layar di perangkat lain"):
        st.markdown(f"[Buka layar di tab baru]({URL})")
        st.caption(f"HP/TV satu WiFi: `http://<IP laptop>:{LAYAR_PORT}/?ruang=Kelas%20A`")

    # ---- Asisten Novakala (LLM, opsional) ----
    with st.expander("🤖 Asisten Novakala (AI)", expanded=False):
        st.caption("Opsional. Peringatan lampu, buzzer, dan layar tetap jalan tanpa fitur ini. "
                   "Jawaban hanya memakai data asli dari alat.")
        key = os.environ.get("GEMINI_API_KEY", "")
        if not key:
            try:
                key = st.secrets.get("GEMINI_API_KEY", "")
            except Exception:
                key = ""
        if not key:
            key = st.text_input("Gemini API key", type="password", key="gemini_key",
                                help="Buat gratis di Google AI Studio. Disimpan hanya selama halaman ini terbuka, "
                                     "tidak ditulis ke file atau kode.")
        if not key:
            st.info("Masukkan Gemini API key untuk memakai asisten.")
        else:
            def show_llm(out):
                def body():
                    st.markdown(out[0].replace(core.ReportStore.MARK_SEMENTARA, ""))
                    if out[1] and out[1].startswith("tersimpan"):
                        st.caption(f"📁 {out[1]} (folder laporan_kejadian)")
                    elif out[1]:
                        st.caption(f"Model: {out[1]} · {out[2]} · dibuat AI dari data alat, periksa kembali. "
                                   "Info gempa resmi: BMKG.")
                if hasattr(st, "dialog"):
                    st.dialog(out[3] if len(out) > 3 else "Asisten Novakala", width="large")(body)()
                else:
                    body()

            def tanya_llm(prompt, judul):
                try:
                    with st.spinner("Asisten sedang menulis…"):
                        text, model = core.gemini_generate(key, prompt)
                    ss.llm_out = (text, model, time.strftime("%H:%M:%S"), judul)
                    show_llm(ss.llm_out)
                except Exception as e:
                    ss.llm_out = (f"⚠️ {e}", None, time.strftime("%H:%M:%S"), judul)
            reports.key = key           # hanya di memori
            reports.auto = st.toggle("Simpan laporan otomatis tiap kejadian", value=reports.auto,
                                     help="Setiap kejadian siaga/bahaya yang selesai dibuatkan 1 laporan dan "
                                          "disimpan di folder laporan_kejadian. 2 kejadian = 2 laporan.")
            if st.button("📝 Buat laporan kejadian", use_container_width=True):
                evs = mon.events()
                todo = reports.pending(mon) or ([e for e in evs if not e["end"]] + evs[-1:])[:1]
                if not evs:
                    ss.llm_out = ("Belum ada kejadian getaran yang tercatat. Kondisi aman.", "-",
                                  time.strftime("%H:%M:%S"), "📝 Laporan kejadian")
                    show_llm(ss.llm_out)
                else:
                    last = None
                    with st.spinner(f"Asisten menulis {len(todo)} laporan…"):
                        for ev in todo:
                            try:
                                last = reports.make(mon, ev, key) or last
                            except Exception as e:
                                st.warning(f"⚠️ {e}")
                                break
                    if last:
                        ss.llm_out = (last.read_text(encoding="utf-8"), "tersimpan: " + last.name,
                                      time.strftime("%H:%M:%S"), "📝 Laporan kejadian")
                        show_llm(ss.llm_out)
            q = st.text_input("Tanya asisten", placeholder="Kenapa tadi statusnya BAHAYA?", key="llm_q")
            if st.button("Tanya", use_container_width=True, disabled=not q.strip()):
                tanya_llm(core.llm_prompt_tanya(core.llm_data(mon), q.strip()), "💬 " + q.strip()[:60])
            out = ss.get("llm_out")
            if out:
                if out[1] is None:
                    st.warning(out[0])
                elif st.button("📄 Buka jawaban terakhir", use_container_width=True):
                    show_llm(out)
            saved = reports.list()
            with st.popover(f"📂 Riwayat laporan ({len(saved)})", use_container_width=True):
                if not saved:
                    st.caption("Belum ada laporan. Laporan dibuat otomatis setelah kejadian selesai.")
                if saved and st.checkbox("Hapus semua laporan", key="del_chk"):
                    if st.button("🗑️ Ya, hapus semua", key="del_all"):
                        for f in reports.dir.glob("kejadian_*.md"):
                            f.unlink(missing_ok=True)
                        st.rerun()
                for name, text in saved[:30]:
                    judul = text.splitlines()[0].lstrip("# ").strip() if text else name
                    judul = judul.replace("Laporan kejadian ", "").replace("Kejadian ", "")
                    c1, c2 = st.columns([3, 1])
                    if c1.button(judul, key="open_" + name, use_container_width=True):
                        ss.llm_out = (text, "tersimpan: " + name, "", "📝 Laporan kejadian")
                        show_llm(ss.llm_out)
                    c2.download_button("⬇️", text, file_name=name, mime="text/markdown", key="dl_" + name)
                st.caption(f"Folder: {reports.dir}")
            with st.popover("Lihat data yang dikirim ke AI"):
                st.json(core.llm_data(mon))
