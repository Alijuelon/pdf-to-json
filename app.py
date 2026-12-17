# app.py
import streamlit as st
import pandas as pd
import sqlite3
import json
import tempfile
from pathlib import Path

# --- Konfigurasi halaman ---
st.set_page_config(page_title="PDF → JSON/SQL", layout="wide")
st.title("📄 PDF to JSON / SQL Converter")

# --- Upload PDF ---
uploaded_file = st.file_uploader("Upload PDF", type=["pdf"])

if uploaded_file:
    with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
        tmp.write(uploaded_file.getvalue())
        pdf_path = tmp.name

    st.success(f"File tersimpan sementara: `{pdf_path}`")

    # --- Pilih metode ekstraksi ---
    method = st.radio(
        "Metode ekstraksi tabel:",
        ["Camelot (lattice)", "Camelot (stream)", "pdfplumber"],
        horizontal=True,
    )

    if st.button("🚀 Ekstrak Tabel"):
        tables_data = []  # list of DataFrame

        try:
            if method.startswith("Camelot"):
                import camelot

                flavor = "lattice" if "lattice" in method else "stream"
                tables = camelot.read_pdf(pdf_path, flavor=flavor)

                if len(tables) == 0:
                    st.warning("Tidak ada tabel ditemukan dengan metode ini.")
                else:
                    for i, tbl in enumerate(tables):
                        df = tbl.df
                        tables_data.append(df)
                        st.subheader(f"Tabel {i+1} (shape={df.shape})")
                        st.dataframe(df)

            else:  # pdfplumber
                import pdfplumber

                with pdfplumber.open(pdf_path) as pdf:
                    for page_num, page in enumerate(pdf.pages):
                        extracted = page.extract_tables()
                        for i, table in enumerate(extracted):
                            if table:
                                df = pd.DataFrame(table[1:], columns=table[0])
                                tables_data.append(df)
                                st.subheader(f"Tabel page {page_num+1} #{i+1}")
                                st.dataframe(df)

            # --- Simpan ke session_state agar bisa diunduh ---
            if tables_data:
                st.session_state["tables_data"] = tables_data
                st.success(f"✅ {len(tables_data)} tabel berhasil diekstrak.")

        except Exception as e:
            st.error(f"Ekstraksi gagal: {e}")

    # --- Ekspor ---
    if "tables_data" in st.session_state and st.session_state["tables_data"]:
        tables_data = st.session_state["tables_data"]

        st.divider()
        st.subheader("📤 Ekspor Hasil")

        col1, col2 = st.columns(2)

        # --- JSON ---
        with col1:
            if st.button("Unduh sebagai JSON"):
                json_payload = {
                    f"table_{i+1}": df.to_dict(orient="records")
                    for i, df in enumerate(tables_data)
                }
                st.download_button(
                    label="📥 Download JSON",
                    data=json.dumps(json_payload, indent=2, default=str),
                    file_name="extracted_tables.json",
                    mime="application/json",
                )

        # --- SQLite ---
        with col2:
            if st.button("Buat & Unduh SQLite DB"):
                db_path = Path(tempfile.gettempdir()) / "extracted_tables.db"
                conn = sqlite3.connect(db_path)

                for i, df in enumerate(tables_data):
                    table_name = f"pdf_table_{i+1}"
                    df.to_sql(table_name, conn, if_exists="replace", index=False)

                conn.close()
                with open(db_path, "rb") as f:
                    st.download_button(
                        label="📥 Download SQLite DB",
                        data=f,
                        file_name="extracted_tables.db",
                        mime="application/octet-stream",
                    )
