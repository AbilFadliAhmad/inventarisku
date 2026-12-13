# db.py
"""
Inisialisasi database SQLite untuk aplikasi inventaris.
Modul ini otomatis menginisialisasi database ketika di-import
(yaitu saat app.py dijalankan).
"""
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "inventory.db")


def get_db():
    """Koneksi SQLite dengan row_factory (akses kolom via nama)."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# ============================================================
# SKEMA TABEL
# ============================================================
SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    NOT NULL UNIQUE,
    default_life  INTEGER NOT NULL DEFAULT 5,
    default_method TEXT   NOT NULL DEFAULT 'straight_line'
);

CREATE TABLE IF NOT EXISTS assets (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT    NOT NULL UNIQUE,
    name            TEXT    NOT NULL,
    category_id     INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    purchase_date   TEXT    NOT NULL,             -- format: YYYY-MM-DD
    purchase_price  REAL    NOT NULL,
    salvage_value   REAL    NOT NULL DEFAULT 0,
    useful_life     INTEGER NOT NULL,             -- dalam tahun
    method          TEXT    NOT NULL DEFAULT 'straight_line'
                    CHECK (method IN ('straight_line', 'double_declining')),
    status          TEXT    NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'disposed')),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS depreciation_entries (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id          INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    period            TEXT    NOT NULL,           -- format: YYYY-MM
    depreciation_amt  REAL    NOT NULL,
    accumulated_amt   REAL    NOT NULL,
    book_value        REAL    NOT NULL,
    UNIQUE (asset_id, period)
);

CREATE INDEX IF NOT EXISTS idx_assets_status   ON assets(status);
CREATE INDEX IF NOT EXISTS idx_dep_asset       ON depreciation_entries(asset_id);
CREATE INDEX IF NOT EXISTS idx_dep_period      ON depreciation_entries(period);
"""


# ============================================================
# SEED DATA — Kategori default
# ============================================================
SEED_CATEGORIES = [
    ("Elektronik", 4, "straight_line"),
    ("Kendaraan", 8, "double_declining"),
    ("Furniture", 5, "straight_line"),
    ("Bangunan", 20, "straight_line"),
    ("Mesin", 10, "straight_line"),
]


# ============================================================
# INISIALISASI
# ============================================================
def init_db():
    """Buat tabel & seed data jika belum ada. Idempotent."""
    conn = get_db()
    try:
        conn.executescript(SCHEMA)
        # Seed kategori hanya jika tabel masih kosong
        count = conn.execute("SELECT COUNT(*) AS c FROM categories").fetchone()["c"]
        if count == 0:
            conn.executemany(
                "INSERT INTO categories (name, default_life, default_method) "
                "VALUES (?, ?, ?)",
                SEED_CATEGORIES,
            )
        conn.commit()
        print(f"[db] Database siap: {DB_PATH}")
    finally:
        conn.close()


# ============================================================
# AUTO-INIT
# Jalankan saat modul ini di-import (yang terjadi ketika app.py
# dijalankan). Memenuhi syarat: "app.py jalan → db.py terinisialisasi".
# ============================================================
init_db()