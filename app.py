# app.py
"""
Aplikasi Inventaris + Penyusutan
Flask + SQLite + Jinja + Tailwind + SweetAlert2
"""
import os
from datetime import datetime
from flask import (
    Flask, render_template, request, jsonify, abort,
)
import db as dbmod   # ← auto-init DB saat di-import

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev-secret-change-me')


# ============================================================
# DEPRECIATION ENGINE (pure functions, mudah di-unit-test)
# ============================================================
def _add_months(year: int, month: int, offset: int) -> str:
    m = month - 1 + offset
    y = year + m // 12
    m = m % 12 + 1
    return f"{y:04d}-{m:02d}"


def generate_schedule(asset: dict) -> list:
    """
    Hasilkan jadwal penyusutan lengkap (per bulan).
    Input : dict {purchase_price, salvage_value, useful_life,
                  method, purchase_date 'YYYY-MM-DD'}
    Output: [{period, depreciation_amt, accumulated_amt, book_value}, ...]

    Catatan: DDB tidak dipaksa exact ke salvage di akhir (perilaku standar);
    gunakan straight_line bila butuh presisi sampai nilai residu.
    """
    price   = float(asset['purchase_price'])
    salvage = float(asset['salvage_value'])
    life    = int(asset['useful_life'])
    method  = asset['method']
    y0, m0  = map(int, asset['purchase_date'].split('-')[:2])

    entries, accumulated, book = [], 0.0, price

    def _append(period, dep):
        nonlocal accumulated, book
        dep = round(dep, 2)
        if dep <= 0:
            return False
        accumulated = round(accumulated + dep, 2)
        book = round(max(book - dep, salvage), 2)
        entries.append({
            'period': period,
            'depreciation_amt': dep,
            'accumulated_amt': accumulated,
            'book_value': book,
        })
        return True

    if method == 'straight_line':
        monthly = (price - salvage) / life / 12 if life else 0
        for i in range(life * 12):
            dep = monthly
            if book - dep < salvage:
                dep = book - salvage
            if not _append(_add_months(y0, m0, i), dep):
                break

    elif method == 'double_declining':
        rate = 2.0 / life if life else 0
        for yr in range(life):
            year_dep = book * rate
            if book - year_dep < salvage:      # cap agar tidak < salvage
                year_dep = book - salvage
            if year_dep <= 0:
                break
            monthly = year_dep / 12
            for m in range(12):
                dep = monthly
                if book - dep < salvage:
                    dep = book - salvage
                if not _append(_add_months(y0, m0, yr * 12 + m), dep):
                    break
            if book <= salvage:
                break
    else:
        raise ValueError(f"Metode tidak dikenal: {method}")

    return entries


# ============================================================
# HELPERS
# ============================================================
def _next_asset_code(conn) -> str:
    prefix = f"AST-{datetime.now().strftime('%Y%m%d')}-"
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM assets WHERE code LIKE ?", (prefix + '%',)
    ).fetchone()
    return f"{prefix}{row['c'] + 1:03d}"


def _validate_asset(payload: dict) -> dict:
    """Validasi + normalisasi payload. Raise ValueError jika invalid."""
    def _req(key, label):
        v = payload.get(key)
        if v is None or str(v).strip() == '':
            raise ValueError(f"{label} wajib diisi")
        return v

    code = str(payload.get('code', '')).strip()
    name = str(_req('name', 'Nama aset')).strip()

    date_raw = _req('purchase_date', 'Tanggal perolehan')
    try:
        purchase_date = datetime.strptime(date_raw, '%Y-%m-%d').date().isoformat()
    except (ValueError, AttributeError):
        raise ValueError("Format tanggal perolehan harus YYYY-MM-DD")

    try:
        purchase_price = float(_req('purchase_price', 'Harga perolehan'))
        salvage_value  = float(payload.get('salvage_value') or 0)
        useful_life    = int(_req('useful_life', 'Umur ekonomis'))
    except (TypeError, ValueError):
        raise ValueError("Harga / nilai residu / umur harus berupa angka")

    if purchase_price <= 0:
        raise ValueError("Harga perolehan harus > 0")
    if salvage_value < 0:
        raise ValueError("Nilai residu tidak boleh negatif")
    if salvage_value >= purchase_price:
        raise ValueError("Nilai residu harus lebih kecil dari harga perolehan")
    if useful_life <= 0:
        raise ValueError("Umur ekonomis harus > 0")

    method = payload.get('method', 'straight_line')
    if method not in ('straight_line', 'double_declining'):
        raise ValueError("Metode penyusutan tidak valid")

    category_id = payload.get('category_id')
    if category_id in (None, '', '0', '__new__'):     # ← tambah '__new__'
        category_id = None
    else:
        try:
            category_id = int(category_id)
        except (TypeError, ValueError):
            raise ValueError("Kategori tidak valid")

    return {
        'code': code or None,
        'name': name,
        'category_id': category_id,
        'purchase_date': purchase_date,
        'purchase_price': purchase_price,
        'salvage_value': salvage_value,
        'useful_life': useful_life,
        'method': method,
    }


def _write_schedule(conn, asset_id: int, schedule: list):
    conn.execute("DELETE FROM depreciation_entries WHERE asset_id = ?", (asset_id,))
    conn.executemany(
        """INSERT INTO depreciation_entries
           (asset_id, period, depreciation_amt, accumulated_amt, book_value)
           VALUES (?, ?, ?, ?, ?)""",
        [(asset_id, e['period'], e['depreciation_amt'],
          e['accumulated_amt'], e['book_value']) for e in schedule],
    )

def _resolve_category(conn, payload: dict, data: dict) -> None:
    """
    Jika payload punya 'new_category_name' (dan tidak kosong):
      - Cari kategori dengan nama sama → pakai kalau ada
      - Kalau belum ada → INSERT kategori baru (default_life & default_method
        diambil dari field umur/metode form yang sedang diisi)
      - Set data['category_id'] ke hasilnya.
    Kalau tidak ada → biarkan data['category_id'] apa adanya.
    """
    raw = (payload.get('new_category_name') or '').strip()
    if not raw:
        return

    row = conn.execute(
        "SELECT id FROM categories WHERE name = ?", (raw,)
    ).fetchone()

    if row:
        data['category_id'] = row['id']
        return

    cur = conn.execute(
        "INSERT INTO categories (name, default_life, default_method) "
        "VALUES (?, ?, ?)",
        (raw, data['useful_life'], data['method'])
    )
    data['category_id'] = cur.lastrowid


def _current_book_value(conn, asset_id: int, fallback: float) -> float:
    period = datetime.now().strftime('%Y-%m')
    row = conn.execute(
        """SELECT book_value FROM depreciation_entries
           WHERE asset_id = ? AND period <= ?
           ORDER BY period DESC LIMIT 1""",
        (asset_id, period),
    ).fetchone()
    return row['book_value'] if row else fallback


def _json_ok(data=None, msg='OK', code=200):
    return jsonify({'ok': True, 'msg': msg, 'data': data}), code


def _json_err(msg, code=400):
    return jsonify({'ok': False, 'msg': msg}), code


# ============================================================
# PAGE ROUTES (render HTML)
# ============================================================
@app.route('/')
def index():
    conn = dbmod.get_db()
    cur_period = datetime.now().strftime('%Y-%m')

    sql = """
        SELECT a.*, c.name AS category_name,
          COALESCE(
            (SELECT book_value FROM depreciation_entries
             WHERE asset_id = a.id AND period <= ?
             ORDER BY period DESC LIMIT 1),
            a.purchase_price
          ) AS current_book_value,
          COALESCE(
            (SELECT accumulated_amt FROM depreciation_entries
             WHERE asset_id = a.id AND period <= ?
             ORDER BY period DESC LIMIT 1),
            0
          ) AS accumulated
        FROM assets a
        LEFT JOIN categories c ON c.id = a.category_id
        ORDER BY a.created_at DESC, a.id DESC
    """
    assets = conn.execute(sql, [cur_period, cur_period]).fetchall()
    categories = conn.execute(
        "SELECT * FROM categories ORDER BY name"
    ).fetchall()

    total_cost = sum(float(a['purchase_price']) for a in assets)
    total_book = sum(float(a['current_book_value']) for a in assets)
    conn.close()

    return render_template(
            'index.html',
            assets=assets, 
            categories=categories,
            total_cost=total_cost, 
            total_book=total_book
        )


@app.route('/assets/new')
def asset_new():
    conn = dbmod.get_db()
    categories = conn.execute("SELECT * FROM categories ORDER BY name").fetchall()
    conn.close()
    return render_template('asset_form.html', asset=None, categories=categories)


@app.route('/assets/<int:asset_id>')
def asset_detail(asset_id):
    conn = dbmod.get_db()
    asset = conn.execute(
        """SELECT a.*, c.name AS category_name
           FROM assets a LEFT JOIN categories c ON c.id = a.category_id
           WHERE a.id = ?""", (asset_id,)
    ).fetchone()
    if not asset:
        conn.close(); abort(404)

    schedule = conn.execute(
        "SELECT * FROM depreciation_entries WHERE asset_id = ? ORDER BY period",
        (asset_id,)
    ).fetchall()
    cur_period  = datetime.now().strftime('%Y-%m')
    current_book = _current_book_value(conn, asset_id, float(asset['purchase_price']))
    conn.close()

    return render_template('asset_detail.html',
                           asset=asset, schedule=schedule,
                           current_period=cur_period, current_book=current_book)


@app.route('/assets/<int:asset_id>/edit')
def asset_edit(asset_id):
    conn = dbmod.get_db()
    asset = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if not asset:
        conn.close(); abort(404)
    categories = conn.execute("SELECT * FROM categories ORDER BY name").fetchall()
    conn.close()
    return render_template('asset_form.html', asset=asset, categories=categories)


@app.route('/reports')
def reports():
    conn = dbmod.get_db()
    cur_period = datetime.now().strftime('%Y-%m')
    period = request.args.get('period', '').strip() or cur_period

    by_category = conn.execute("""
        SELECT c.name AS category, COUNT(a.id) AS count,
               SUM(a.purchase_price) AS total_cost,
               SUM(COALESCE(
                 (SELECT book_value FROM depreciation_entries
                  WHERE asset_id = a.id AND period <= ?
                  ORDER BY period DESC LIMIT 1),
                 a.purchase_price
               )) AS total_book
        FROM assets a
        LEFT JOIN categories c ON c.id = a.category_id
        WHERE a.status = 'active'
        GROUP BY c.id, c.name
        ORDER BY total_book DESC
    """, (cur_period,)).fetchall()

    monthly_dep = conn.execute(
        "SELECT COALESCE(SUM(depreciation_amt),0) AS t FROM depreciation_entries WHERE period = ?",
        (period,)
    ).fetchone()['t']

    top_assets = conn.execute("""
        SELECT a.code, a.name, d.depreciation_amt, d.accumulated_amt, d.book_value
        FROM depreciation_entries d
        JOIN assets a ON a.id = d.asset_id
        WHERE d.period = ?
        ORDER BY d.depreciation_amt DESC
        LIMIT 10
    """, (period,)).fetchall()
    conn.close()

    return render_template('reports.html',
                           period=period, current_period=cur_period,
                           by_category=by_category,
                           monthly_dep=monthly_dep, top_assets=top_assets)


# ============================================================
# JSON API (dipakai frontend via fetch + SweetAlert2)
# ============================================================
@app.route('/api/assets', methods=['POST'])
def api_create_asset():
    payload = request.get_json(silent=True) or {}
    try:
        data = _validate_asset(payload)
    except ValueError as e:
        return _json_err(str(e))

    conn = dbmod.get_db()
    try:
        if not data['code']:
            data['code'] = _next_asset_code(conn)
        if conn.execute("SELECT 1 FROM assets WHERE code = ?",
                        (data['code'],)).fetchone():
            return _json_err(f"Kode aset '{data['code']}' sudah dipakai", 409)

          # ⬇️ TAMBAHAN: resolve kategori baru (atau reuse existing)
        _resolve_category(conn, payload, data)

        cur = conn.execute(
            """INSERT INTO assets
               (code, name, category_id, purchase_date, purchase_price,
                salvage_value, useful_life, method, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')""",
            (data['code'], data['name'], data['category_id'],
             data['purchase_date'], data['purchase_price'],
             data['salvage_value'], data['useful_life'], data['method'])
        )
        asset_id = cur.lastrowid

        _write_schedule(conn, asset_id, generate_schedule(data))
        conn.commit()
        return _json_ok({'id': asset_id, 'code': data['code']},
                        'Aset berhasil ditambahkan', 201)
    except Exception as e:
        conn.rollback()
        return _json_err(f"Gagal menyimpan: {e}", 500)
    finally:
        conn.close()


@app.route('/api/assets/<int:asset_id>', methods=['PUT'])
def api_update_asset(asset_id):
    payload = request.get_json(silent=True) or {}
    try:
        data = _validate_asset(payload)
    except ValueError as e:
        return _json_err(str(e))

    conn = dbmod.get_db()
    try:
        existing = conn.execute("SELECT * FROM assets WHERE id = ?",
                                (asset_id,)).fetchone()
        if not existing:
            return _json_err("Aset tidak ditemukan", 404)

        if not data['code']:
            data['code'] = existing['code']
        if conn.execute("SELECT 1 FROM assets WHERE code = ? AND id <> ?",
                        (data['code'], asset_id)).fetchone():
            return _json_err(f"Kode aset '{data['code']}' sudah dipakai", 409)

         # ⬇️ TAMBAHAN: resolve kategori baru (atau reuse existing)
        _resolve_category(conn, payload, data)

        conn.execute(
            """UPDATE assets SET
                 code=?, name=?, category_id=?, purchase_date=?,
                 purchase_price=?, salvage_value=?, useful_life=?, method=?
               WHERE id=?""",
            (data['code'], data['name'], data['category_id'],
             data['purchase_date'], data['purchase_price'],
             data['salvage_value'], data['useful_life'], data['method'],
             asset_id)
        )
        _write_schedule(conn, asset_id, generate_schedule(data))
        conn.commit()
        return _json_ok({'id': asset_id}, 'Aset berhasil diperbarui')
    except Exception as e:
        conn.rollback()
        return _json_err(f"Gagal memperbarui: {e}", 500)
    finally:
        conn.close()


@app.route('/api/assets/<int:asset_id>', methods=['DELETE'])
def api_delete_asset(asset_id):
    conn = dbmod.get_db()
    try:
        cur = conn.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
        conn.commit()
        if cur.rowcount == 0:
            return _json_err("Aset tidak ditemukan", 404)
        return _json_ok(msg='Aset berhasil dihapus')
    finally:
        conn.close()


@app.route('/api/assets/<int:asset_id>/dispose', methods=['POST'])
def api_dispose_asset(asset_id):
    conn = dbmod.get_db()
    try:
        cur = conn.execute(
            "UPDATE assets SET status='disposed' WHERE id=?", (asset_id,)
        )
        conn.commit()
        if cur.rowcount == 0:
            return _json_err("Aset tidak ditemukan", 404)
        return _json_ok(msg='Aset ditandai sebagai dilepas')
    finally:
        conn.close()


# ============================================================
# ERROR HANDLER
# ============================================================
@app.errorhandler(404)
def not_found(e):
    if request.path.startswith('/api/'):
        return _json_err('Endpoint tidak ditemukan', 404)
    return ("<h1 style='font-family:sans-serif'>404</h1>"
            "<p style='font-family:sans-serif'>Halaman tidak ditemukan.</p>"), 404


if __name__ == '__main__':
    print("[app] Server → http://127.0.0.1:5000")
    app.run(debug=True)