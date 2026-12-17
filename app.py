# app.py
import streamlit as st
import pandas as pd
import json
import sqlite3
import tempfile
from pathlib import Path
from io import BytesIO

import pymupdf
import pytesseract
from pytesseract import Output
from PIL import Image
import cv2
import numpy as np

st.set_page_config(page_title="PDF & Image → JSON / SQL", layout="wide")
st.title("📄 PDF & 🖼️ Gambar → JSON / SQLite")
st.caption("Mendukung PDF digital, PDF scan/campuran (Hybrid OCR), serta gambar JPG/PNG.")


# ============================================================
# UTILITAS: Konversi DataFrame → JSON / SQLite
# ============================================================

def build_json_payload(tables: list[pd.DataFrame]) -> str:
    payload = {
        f"table_{i+1}": df.to_dict(orient="records")
        for i, df in enumerate(tables)
    }
    return json.dumps(payload, indent=2, default=str, ensure_ascii=False)


def build_sqlite_bytes(tables: list[pd.DataFrame]) -> bytes:
    tmp = Path(tempfile.gettempdir()) / "extracted_tables.db"
    if tmp.exists():
        tmp.unlink()
    conn = sqlite3.connect(tmp)
    for i, df in enumerate(tables):
        # Pastikan nama kolom unik dan aman untuk SQL
        df_safe = df.copy()
        df_safe.columns = [
            f"col_{j}" if str(c).strip() == "" else str(c).strip().replace(" ", "_")
            for j, c in enumerate(df_safe.columns)
        ]
        df_safe.to_sql(f"pdf_table_{i+1}", conn, if_exists="replace", index=False)
    conn.close()
    return tmp.read_bytes()


# ============================================================
# JALUR 1: PDF — Hybrid OCR via PyMuPDF + Camelot (opsional)
# ============================================================

def extract_tables_from_pdf(pdf_bytes: bytes, use_camelot: bool = True) -> list[pd.DataFrame]:
    """
    Strategi:
      1. PyMuPDF Hybrid OCR menghasilkan markdown (menangani scan page otomatis).
      2. Camelot mengekstrak tabel terstruktur dari halaman digital.
      3. Jika Camelot tidak menemukan tabel, fallback ke pdfplumber.
    """
    tables: list[pd.DataFrame] = []

    # --- 1) PyMuPDF: teks/markdown dengan Hybrid OCR ---
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    md_text = doc.to_markdown()  # OCR otomatis pada halaman tanpa text layer
    doc.close()

    # --- 2) Camelot untuk tabel PDF digital ---
    if use_camelot:
        try:
            import camelot
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as f:
                f.write(pdf_bytes)
                pdf_path = f.name

            for flavor in ("lattice", "stream"):
                try:
                    c_tables = camelot.read_pdf(pdf_path, flavor=flavor)
                    if len(c_tables) > 0:
                        for tbl in c_tables:
                            df = tbl.df
                            if df.shape[0] > 1 and df.shape[1] > 1:
                                tables.append(df)
                        break  # jika lattice berhasil, tidak perlu stream
                except Exception:
                    continue
        except ImportError:
            pass

    # --- 3) Fallback: pdfplumber jika belum ada tabel ---
    if not tables:
        try:
            import pdfplumber
            with pdfplumber.open(BytesIO(pdf_bytes)) as pdf:
                for page in pdf.pages:
                    extracted = page.extract_tables()
                    for raw_table in extracted:
                        if raw_table and len(raw_table) > 1:
                            header = raw_table[0]
                            rows = raw_table[1:]
                            df = pd.DataFrame(rows, columns=header)
                            tables.append(df)
        except Exception:
            pass

    # --- 4) Jika masih kosong, kembalikan markdown sebagai satu "tabel" teks ---
    if not tables and md_text.strip():
        tables.append(pd.DataFrame({"markdown_text": [md_text.strip()]}))

    return tables


# ============================================================
# JALUR 2: Gambar — OCR + rekonstruksi grid
# ============================================================

def image_to_tables(image_bytes: bytes, lang: str = "eng") -> list[pd.DataFrame]:
    """
    Rekonstruksi tabel dari gambar menggunakan koordinat blok teks.
    Mode --psm 6 direkomendasikan untuk gambar tabel.
    """
    img = Image.open(BytesIO(image_bytes)).convert("RGB")
    img_np = np.array(img)

    # Praproses ringan: grayscale + threshold adaptif
    gray = cv2.cvtColor(img_np, cv2.COLOR_RGB2GRAY)
    thresh = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10
    )

    ocr_data = pytesseract.image_to_data(
        thresh,
        output_type=Output.DICT,
        config="--oem 3 --psm 6",
        lang=lang,
    )

    rows: dict[int, dict[int, str]] = {}
    for i in range(len(ocr_data["text"])):
        text = ocr_data["text"][i].strip()
        conf = int(ocr_data["conf"][i])
        if not text or conf < 60:
            continue

        # Skala koordinat → indeks baris/kolom (toleransi 18 px)
        row_idx = round(ocr_data["top"][i] / 18)
        col_idx = round(ocr_data["left"][i] / 18)
        rows.setdefault(row_idx, {})[col_idx] = text

    if not rows:
        return [pd.DataFrame({"ocr_text": [pytesseract.image_to_string(thresh, lang=lang)]})]

    # Susun menjadi matriks persegi
    max_col = max(max(cols.keys()) for cols in rows.values())
    matrix = []
    for r in sorted(rows.keys()):
        cols = rows[r]
        matrix.append([cols.get(c, "") for c in range(max_col + 1)])

    df = pd.DataFrame(matrix)
    # Jadikan baris pertama sebagai header jika terlihat seperti header
    if df.shape[0] > 1 and df.iloc[0].notna().any():
        df.columns = [str(c) if str(c).strip() else f"col_{j}" for j, c in enumerate(df.iloc[0])]
        df = df.iloc[1:].reset_index(drop=True)

    return [df]


# ============================================================
# UI STREAMLIT
# ============================================================

uploaded = st.file_uploader(
    "Unggah PDF atau gambar",
    type=["pdf", "png", "jpg", "jpeg"],
    help="PDF digital/scan/campuran, atau gambar JPG/PNG berisi tabel/teks.",
)

if uploaded:
    file_bytes = uploaded.getvalue()
    is_pdf = uploaded.type == "application/pdf"
    is_image = uploaded.type in ("image/png", "image/jpeg")

    st.info(f"Terdeteksi: **{uploaded.name}** ({uploaded.type})")

    # Opsi OCR bahasa untuk gambar
    ocr_lang = "eng"
    if is_image:
        ocr_lang = st.selectbox(
            "Bahasa OCR untuk gambar",
            ["eng", "ind", "eng+ind", "chi_sim+eng"],
            index=0,
            help="Pilih bahasa yang sesuai dengan isi gambar.",
        )

    use_camelot = True
    if is_pdf:
        use_camelot = st.checkbox(
            "Gunakan Camelot untuk tabel PDF digital (lebih akurat untuk tabel bergaris)",
            value=True,
        )

    if st.button("🚀 Ekstrak Data", type="primary"):
        with st.spinner("Sedang memproses..."):
            try:
                if is_pdf:
                    tables = extract_tables_from_pdf(file_bytes, use_camelot=use_camelot)
                elif is_image:
                    tables = image_to_tables(file_bytes, lang=ocr_lang)
                else:
                    st.error("Format file tidak didukung.")
                    st.stop()

                if not tables:
                    st.warning("Tidak ada data yang berhasil diekstrak.")
                    st.stop()

                st.session_state["tables"] = tables
                st.success(f"✅ {len(tables)} tabel/blok data berhasil diekstrak.")

            except Exception as e:
                st.error(f"Ekstraksi gagal: {e}")
                st.exception(e)

    # --- Tampilkan hasil & ekspor ---
    if "tables" in st.session_state and st.session_state["tables"]:
        tables = st.session_state["tables"]

        st.divider()
        st.subheader("📊 Hasil Ekstraksi")
        for i, df in enumerate(tables):
            with st.expander(f"Tabel {i+1} — shape={df.shape}", expanded=(i == 0)):
                st.dataframe(df, use_container_width=True)

        st.divider()
        st.subheader("📤 Ekspor")

        col_json, col_sql = st.columns(2)

        with col_json:
            json_str = build_json_payload(tables)
            st.download_button(
                label="📥 Unduh JSON",
                data=json_str,
                file_name="extracted_data.json",
                mime="application/json",
                use_container_width=True,
            )

        with col_sql:
            sqlite_bytes = build_sqlite_bytes(tables)
            st.download_button(
                label="📥 Unduh SQLite (.db)",
                data=sqlite_bytes,
                file_name="extracted_tables.db",
                mime="application/octet-stream",
                use_container_width=True,
            )

        # Preview JSON (opsional, membantu verifikasi cepat)
        with st.expander("🔍 Preview JSON"):
            st.code(json_str[:4000] + ("..." if len(json_str) > 4000 else ""), language="json")
