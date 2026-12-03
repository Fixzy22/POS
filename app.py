import io
import json
import os
import secrets
import threading
from datetime import date, datetime
from decimal import Decimal
from functools import wraps

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from flask import (
    Flask, abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for,
)

from config import (
    ADMIN_PASSWORD, ADMIN_USERNAME, COMPANY_ADDRESS, COMPANY_EMAIL, COMPANY_NAME,
    COMPANY_PHONE, COMPANY_TAGLINE, CURRENCY_SYMBOL, UNIT_LABELS,
)
from db import (
    count_active_admins, create_user, get_db, init_db, list_users,
    update_user_details, update_user_password, update_user_username,
    username_taken, verify_user, verify_user_password,
)
from exports import build_pdf, build_workbook
from reports import BUSINESS_TZ, fetch_dashboard_revenue, fetch_monthly_performance, fetch_revenue_between
from units import (
    apply_stock_adjustment, compute_total_stock, deduct_stock, has_any_stock,
    singles_per_unit, stock_count, stock_in_units, to_singles, total_stock_singles,
    unit_label, unit_price, VALID_UNITS,
)

VALID_USER_ROLES = ("admin", "user")

def _is_system_admin_username(username: str | None) -> bool:
    return (username or "").strip().lower() == ADMIN_USERNAME.lower()

def _viewer_is_system_admin() -> bool:
    return _is_system_admin_username(session.get("username"))

def _normalize_role(role: str) -> str | None:
    role = (role or "").strip().lower()
    if role in VALID_USER_ROLES:
        return role
    return None

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

@app.context_processor
def inject_company():
    return {
        "company_name": COMPANY_NAME, "company_tagline": COMPANY_TAGLINE,
        "company_address": COMPANY_ADDRESS, "company_phone": COMPANY_PHONE,
        "company_email": COMPANY_EMAIL, "currency_symbol": CURRENCY_SYMBOL,
        "unit_labels": UNIT_LABELS, "current_year": datetime.now().year,
    }

@app.template_filter("localdt")
def localdt_filter(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(BUSINESS_TZ)
        return value.strftime("%Y-%m-%d %H:%M")
    text = str(value or "").replace("T", " ")
    return text[:16]

@app.template_filter("money")
def money_filter(value):
    try:
        return f"{CURRENCY_SYMBOL}{float(value):.2f}"
    except (TypeError, ValueError):
        return f"{CURRENCY_SYMBOL}0.00"

def _json_ready(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(BUSINESS_TZ)
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if hasattr(value, "keys") and not isinstance(value, (str, bytes)):
        return {key: _json_ready(value[key]) for key in value.keys()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return value


@app.template_filter("tojson")
def tojson_filter(value):
    return json.dumps(_json_ready(value))

@app.template_filter("unit_label")
def unit_label_filter(value):
    return unit_label(value)

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if session.get("role") != "admin":
            flash("Admin access required.", "error")
            return redirect(url_for("home"))
        return f(*args, **kwargs)
    return decorated

def staff_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if session.get("role") != "user":
            flash("This area is for staff users only.", "error")
            return redirect(url_for("home"))
        return f(*args, **kwargs)
    return decorated

def home_redirect():
    if session.get("role") == "admin":
        return redirect(url_for("dashboard"))
    return redirect(url_for("pos"))

def _parse_pack_and_prices(form):
    price = float(form.get("price", 0) or 0)
    price_box = float(form.get("price_box", 0) or 0)
    price_row = float(form.get("price_row", 0) or 0)
    units_per_box = max(1, int(form.get("units_per_box", 0) or 0))
    units_per_row = max(1, int(form.get("units_per_row", 0) or 0))
    return price, price_box, price_row, units_per_box, units_per_row

def _parse_stock_counts(form):
    stock_singles = max(0, int(form.get("stock_singles", 0) or 0))
    stock_boxes = max(0, int(form.get("stock_boxes", 0) or 0))
    stock_rows = max(0, int(form.get("stock_rows", 0) or 0))
    return stock_singles, stock_boxes, stock_rows

def _validate_pack_and_prices(price, price_box, price_row, units_per_box, units_per_row):
    if price <= 0 or price_box <= 0 or price_row <= 0:
        return "Set a selling price for singles, boxes, and rows."
    if units_per_box < 1 or units_per_row < 1:
        return "Items per box and items per row must be at least 1."
    return None

def _product_json(p):
    return {
        "id": p["id"], "name": p["name"], "sku": p["sku"],
        "price": p["price"], "price_box": p["price_box"], "price_row": p["price_row"],
        "stock": p["stock"],
        "stock_singles": stock_count(p, "single"), "stock_boxes": stock_count(p, "box"), "stock_rows": stock_count(p, "row"),
        "units_per_box": p["units_per_box"], "units_per_row": p["units_per_row"],
        "stock_single": stock_count(p, "single"), "stock_box": stock_count(p, "box"), "stock_row": stock_count(p, "row"),
    }

_db_initialized = False
_db_init_lock = threading.Lock()

def _safe_db_error(exc: Exception) -> str:
    return f"Database startup failed ({type(exc).__name__}). Check the database connection on the host."

@app.before_request
def ensure_db():
    global _db_initialized
    if request.endpoint == "static" or _db_initialized:
        return
    with _db_init_lock:
        if _db_initialized:
            return
        try:
            init_db()
            with get_db() as conn:
                product_count = conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"]
                user_count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            _db_initialized = True
            app.logger.info("Using Neon Postgres (%s products, %s users)", product_count, user_count)
        except Exception as exc:
            app.logger.exception("Database startup failed")
            return _safe_db_error(exc), 503

@app.route("/")
def index():
    if "user_id" in session:
        return home_redirect()
    return redirect(url_for("login"))

@app.route("/home")
@login_required
def home():
    return home_redirect()

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = verify_user(username, password)
        if user:
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["full_name"] = user.get("full_name") or ""
            session["role"] = user["role"]
            display = user.get("full_name") or user["username"]
            flash(f"Welcome back, {display}!", "success")
            if user["role"] == "admin":
                return redirect(url_for("dashboard"))
            return redirect(url_for("pos"))
        flash("Invalid username or password.", "error")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))

@app.route("/dashboard")
@login_required
@admin_required
def dashboard():
    now = datetime.now(BUSINESS_TZ)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hour = now.hour
    if hour < 12:
        greeting = "Good morning"
    elif hour < 17:
        greeting = "Good afternoon"
    else:
        greeting = "Good evening"
    with get_db() as conn:
        product_count = conn.execute("SELECT COUNT(*) AS c FROM products WHERE is_active = 1").fetchone()["c"]
        sales_today = conn.execute("SELECT COUNT(*) AS c FROM sales WHERE created_at >= ?", (today_start,)).fetchone()["c"]
        recent_sales = conn.execute("SELECT s.*, u.username, u.full_name FROM sales s JOIN users u ON u.id = s.created_by ORDER BY s.created_at DESC LIMIT 8").fetchall()
    return render_template(
        "dashboard.html",
        product_count=product_count,
        sales_today=sales_today,
        recent_sales=recent_sales,
        greeting=greeting,
        today_label=now.strftime("%A, %d %B %Y"),
        shop_open=8 <= hour < 21,
    )


@app.route("/profit")
@login_required
@admin_required
def profit():
    start, end, from_value, to_value, window_error = _resolve_window()
    if window_error:
        flash(window_error, "error")
    with get_db() as conn:
        revenue = fetch_dashboard_revenue(conn)
        months = fetch_monthly_performance(conn, start or None, end or None)
        selected = fetch_revenue_between(conn, start or None, end or None) if (start or end) else None
        expense_total = 0.0
        if start or end:
            clauses, params = [], []
            if start:
                clauses.append("spent_at >= ?")
                params.append(start)
            if end:
                clauses.append("spent_at <= ?")
                params.append(end)
            expense_total = float(conn.execute(
                f"SELECT COALESCE(SUM(amount), 0) AS total FROM expenditures WHERE {' AND '.join(clauses)}",
                params,
            ).fetchone()["total"])
    latest = months[-1] if months else None
    previous = months[-2] if len(months) > 1 else None
    return render_template(
        "profit.html",
        revenue=revenue,
        months=months,
        latest_month=latest,
        previous_month=previous,
        selected=selected,
        expense_total=expense_total,
        date_from=start[:10] if start else "",
        date_to=end[:10] if end else "",
        filtered=bool(start or end),
    )


@app.route("/notifications")
@login_required
@admin_required
def notifications():
    with get_db() as conn:
        low_stock_products = conn.execute(
            "SELECT * FROM products WHERE is_active = 1 AND stock <= low_stock_threshold ORDER BY stock ASC, name"
        ).fetchall()
    return render_template("notifications.html", low_stock_products=low_stock_products)


def _report_rows(conn, start, end):
    sales_clauses, sales_params = [], []
    expense_clauses, expense_params = [], []
    if start:
        sales_clauses.append("s.created_at >= ?")
        sales_params.append(start)
        expense_clauses.append("e.spent_at >= ?")
        expense_params.append(start)
    if end:
        sales_clauses.append("s.created_at <= ?")
        sales_params.append(end)
        expense_clauses.append("e.spent_at <= ?")
        expense_params.append(end)
    sales_where = f"WHERE {' AND '.join(sales_clauses)}" if sales_clauses else ""
    expense_where = f"WHERE {' AND '.join(expense_clauses)}" if expense_clauses else ""
    sales = conn.execute(
        f"""
        SELECT s.sale_number, s.created_at, s.customer_name, s.payment_method, s.total_amount,
               u.username, u.full_name
        FROM sales s
        JOIN users u ON u.id = s.created_by
        {sales_where}
        ORDER BY s.created_at
        """,
        sales_params,
    ).fetchall()
    expenses = conn.execute(
        f"""
        SELECT e.spent_at, e.description, e.category, e.payment_method, e.amount,
               u.username, u.full_name
        FROM expenditures e
        JOIN users u ON u.id = e.created_by
        {expense_where}
        ORDER BY e.spent_at
        """,
        expense_params,
    ).fetchall()
    return sales, expenses


@app.route("/reports/export.<fmt>")
@login_required
@admin_required
def export_report(fmt):
    if fmt not in ("xlsx", "pdf"):
        abort(404)
    start, end, from_value, to_value, window_error = _resolve_window()
    if window_error:
        flash(window_error, "error")
        return redirect(url_for("dashboard"))
    period = f"{from_value or 'the start'} to {to_value or 'now'}" if (start or end) else "All recorded months"
    with get_db() as conn:
        months = fetch_monthly_performance(conn, start or None, end or None)
        payments = fetch_revenue_between(conn, start or None, end or None)["payments"]
        sales, expenses = _report_rows(conn, start or None, end or None)
    if fmt == "xlsx":
        payload = build_workbook(COMPANY_NAME, period, months, payments, sales, expenses)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = "yoky-revenue-report.xlsx"
    else:
        payload = build_pdf(COMPANY_NAME, period, months, payments)
        mime = "application/pdf"
        filename = "yoky-revenue-report.pdf"
    return send_file(io.BytesIO(payload), as_attachment=True, download_name=filename, mimetype=mime)

@app.route("/inventory")
@login_required
def inventory():
    search = request.args.get("q", "").strip()
    with get_db() as conn:
        if search:
            products = conn.execute("SELECT * FROM products WHERE is_active = 1 AND (name ILIKE ? OR sku ILIKE ? OR category ILIKE ?) ORDER BY name", (f"%{search}%", f"%{search}%", f"%{search}%")).fetchall()
        else:
            products = conn.execute("SELECT * FROM products WHERE is_active = 1 ORDER BY name").fetchall()
    return render_template("inventory.html", products=products, search=search, can_manage_inventory=session.get("role") == "admin")

@app.route("/inventory/add", methods=["POST"])
@login_required
@admin_required
def add_product():
    sku = request.form.get("sku", "").strip().upper()
    name = request.form.get("name", "").strip()
    price, price_box, price_row, units_per_box, units_per_row = _parse_pack_and_prices(request.form)
    stock_singles, stock_boxes, stock_rows = _parse_stock_counts(request.form)
    cost = float(request.form.get("cost", 0) or 0)
    category = request.form.get("category", "Spices").strip() or "Spices"
    low_stock = int(request.form.get("low_stock_threshold", 5) or 5)
    description = request.form.get("description", "").strip()

    if not sku or not name:
        flash("SKU and name are required.", "error")
        return redirect(url_for("inventory"))

    price_error = _validate_pack_and_prices(price, price_box, price_row, units_per_box, units_per_row)
    if price_error:
        flash(price_error, "error")
        return redirect(url_for("inventory"))

    stock = compute_total_stock(stock_singles, stock_boxes, stock_rows, units_per_box, units_per_row)

    try:
        with get_db() as conn:
            product_id = conn.execute("INSERT INTO products (sku, name, description, price, price_box, price_row, cost, stock, stock_singles, stock_boxes, stock_rows, units_per_box, units_per_row, category, low_stock_threshold) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id", (sku, name, description, price, price_box, price_row, cost, stock, stock_singles, stock_boxes, stock_rows, units_per_box, units_per_row, category, low_stock)).fetchone()["id"]
            conn.execute("INSERT INTO inventory_logs (product_id, change_amount, previous_stock, new_stock, reason, created_by) VALUES (?, ?, 0, ?, 'Initial stock', ?)", (product_id, stock, stock, session["user_id"]))
        flash(f"Spice '{name}' added successfully.", "success")
    except Exception:
        flash("Could not add product. SKU may already exist.", "error")
    return redirect(url_for("inventory"))

@app.route("/inventory/<int:product_id>/edit", methods=["POST"])
@login_required
@admin_required
def edit_product(product_id):
    name = request.form.get("name", "").strip()
    price, price_box, price_row, units_per_box, units_per_row = _parse_pack_and_prices(request.form)
    stock_singles, stock_boxes, stock_rows = _parse_stock_counts(request.form)
    cost = float(request.form.get("cost", 0) or 0)
    category = request.form.get("category", "Spices").strip() or "Spices"
    low_stock = int(request.form.get("low_stock_threshold", 5) or 5)
    description = request.form.get("description", "").strip()
    is_active = 1 if request.form.get("is_active") == "on" else 0

    if not name:
        flash("Product name is required.", "error")
        return redirect(url_for("inventory"))

    price_error = _validate_pack_and_prices(price, price_box, price_row, units_per_box, units_per_row)
    if price_error:
        flash(price_error, "error")
        return redirect(url_for("inventory"))

    stock = compute_total_stock(stock_singles, stock_boxes, stock_rows, units_per_box, units_per_row)

    with get_db() as conn:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not product:
            flash("Product not found.", "error")
            return redirect(url_for("inventory"))

        previous_stock = product["stock"]
        conn.execute("UPDATE products SET name = ?, description = ?, price = ?, price_box = ?, price_row = ?, cost = ?, stock = ?, stock_singles = ?, stock_boxes = ?, stock_rows = ?, units_per_box = ?, units_per_row = ?, category = ?, low_stock_threshold = ?, is_active = ?, updated_at = datetime('now') WHERE id = ?", (name, description, price, price_box, price_row, cost, stock, stock_singles, stock_boxes, stock_rows, units_per_box, units_per_row, category, low_stock, is_active, product_id))
        if stock != previous_stock:
            conn.execute("INSERT INTO inventory_logs (product_id, change_amount, previous_stock, new_stock, reason, created_by) VALUES (?, ?, ?, ?, 'Stock updated via edit', ?)", (product_id, stock - previous_stock, previous_stock, stock, session["user_id"]))
    flash("Product updated.", "success")
    return redirect(url_for("inventory"))

@app.route("/inventory/<int:product_id>/adjust", methods=["POST"])
@login_required
@admin_required
def adjust_stock(product_id):
    singles = int(request.form.get("adj_singles", 0) or 0)
    boxes = int(request.form.get("adj_boxes", 0) or 0)
    rows = int(request.form.get("adj_rows", 0) or 0)
    reason = request.form.get("reason", "Manual adjustment").strip() or "Manual adjustment"

    with get_db() as conn:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not product:
            flash("Product not found.", "error")
            return redirect(url_for("inventory"))

        if singles == 0 and boxes == 0 and rows == 0:
            flash("Enter a quantity to adjust.", "error")
            return redirect(url_for("inventory"))

        result = apply_stock_adjustment(product, singles, boxes, rows)
        if result is None:
            flash("Stock cannot go below zero.", "error")
            return redirect(url_for("inventory"))

        stock_singles, stock_boxes, stock_rows, new_stock = result
        previous_stock = product["stock"]
        change = new_stock - previous_stock

        conn.execute("UPDATE products SET stock = ?, stock_singles = ?, stock_boxes = ?, stock_rows = ?, updated_at = datetime('now') WHERE id = ?", (new_stock, stock_singles, stock_boxes, stock_rows, product_id))
        conn.execute("INSERT INTO inventory_logs (product_id, change_amount, previous_stock, new_stock, reason, created_by) VALUES (?, ?, ?, ?, ?, ?)", (product_id, change, previous_stock, new_stock, reason, session["user_id"]))
    flash("Stock adjusted successfully.", "success")
    return redirect(url_for("inventory"))

@app.route("/inventory/<int:product_id>/clear-stock", methods=["POST"])
@login_required
@admin_required
def clear_stock(product_id):
    with get_db() as conn:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not product:
            flash("Product not found.", "error")
            return redirect(url_for("inventory"))

        if product["stock"] == 0:
            flash("Stock is already zero.", "error")
            return redirect(url_for("inventory"))

        conn.execute("UPDATE products SET stock = 0, stock_singles = 0, stock_boxes = 0, stock_rows = 0, updated_at = datetime('now') WHERE id = ?", (product_id,))
        conn.execute("INSERT INTO inventory_logs (product_id, change_amount, previous_stock, new_stock, reason, created_by) VALUES (?, ?, ?, 0, 'Stock cleared', ?)", (product_id, -product["stock"], product["stock"], session["user_id"]))
    flash(f"All stock removed for '{product['name']}'.", "success")
    return redirect(url_for("inventory"))

@app.route("/inventory/<int:product_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_product(product_id):
    with get_db() as conn:
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not product:
            flash("Product not found.", "error")
            return redirect(url_for("inventory"))

        sale_count = conn.execute("SELECT COUNT(*) AS c FROM sale_items WHERE product_id = ?", (product_id,)).fetchone()["c"]

        if sale_count > 0:
            if product["stock"] > 0:
                conn.execute("INSERT INTO inventory_logs (product_id, change_amount, previous_stock, new_stock, reason, created_by) VALUES (?, ?, ?, 0, 'Stock cleared on product removal', ?)", (product_id, -product["stock"], product["stock"], session["user_id"]))
            conn.execute("UPDATE products SET is_active = 0, stock = 0, stock_singles = 0, stock_boxes = 0, stock_rows = 0, updated_at = datetime('now') WHERE id = ?", (product_id,))
            flash(f"'{product['name']}' removed from inventory. Past sales records are kept.", "success")
        else:
            conn.execute("DELETE FROM inventory_logs WHERE product_id = ?", (product_id,))
            conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
            flash(f"Product '{product['name']}' permanently deleted.", "success")
    return redirect(url_for("inventory"))

@app.route("/pos")
@login_required
@staff_required
def pos():
    with get_db() as conn:
        products = conn.execute("SELECT * FROM products WHERE is_active = 1 AND (stock_singles > 0 OR stock_boxes > 0 OR stock_rows > 0 OR stock > 0) ORDER BY name").fetchall()
    products_json = [_product_json(p) for p in products]
    return render_template("pos.html", products=products, products_json=products_json)

@app.route("/receipts")
@login_required
@staff_required
def receipts():
    with get_db() as conn:
        products = conn.execute("SELECT * FROM products WHERE is_active = 1 AND (stock_singles > 0 OR stock_boxes > 0 OR stock_rows > 0 OR stock > 0) ORDER BY name").fetchall()
        recent_sales = conn.execute("SELECT s.*, u.username, u.full_name, (SELECT COUNT(*) FROM sale_items si WHERE si.sale_id = s.id) AS item_count FROM sales s JOIN users u ON u.id = s.created_by ORDER BY s.created_at DESC LIMIT 20").fetchall()
    products_json = [_product_json(p) for p in products]
    return render_template("receipts.html", products_json=products_json, recent_sales=recent_sales)

class CheckoutError(Exception):
    pass

@app.route("/api/checkout", methods=["POST"])
@login_required
@staff_required
def checkout():
    data = request.get_json(silent=True) or {}
    items = data.get("items", [])
    payment_method = data.get("payment_method", "cash")
    customer_name = data.get("customer_name", "").strip()
    notes = data.get("notes", "")

    if not items:
        return jsonify({"error": "Cart is empty"}), 400

    sale_number = f"YOKY-{datetime.now(BUSINESS_TZ).strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3).upper()}"

    try:
        with get_db() as conn:
            total = 0.0
            line_items = []

            for item in items:
                product = conn.execute("SELECT * FROM products WHERE id = ? AND is_active = 1", (item["product_id"],)).fetchone()
                if not product:
                    raise CheckoutError(f"Product {item['product_id']} not found")

                unit_type = item.get("unit_type", "single")
                if unit_type not in VALID_UNITS:
                    raise CheckoutError("Invalid unit type")

                qty = int(item["quantity"])
                if qty <= 0:
                    raise CheckoutError("Invalid quantity")

                available = stock_count(product, unit_type)
                if available < qty:
                    raise CheckoutError(f"Insufficient stock for {product['name']} ({unit_label(unit_type)})")

                base_qty = to_singles(qty, unit_type, product)
                price = unit_price(product, unit_type)
                line_total = price * qty
                total += line_total
                line_items.append((product, qty, unit_type, base_qty, price, line_total))

            sale_id = conn.execute("INSERT INTO sales (sale_number, total_amount, payment_method, customer_name, notes, created_by) VALUES (?, ?, ?, ?, ?, ?) RETURNING id", (sale_number, total, payment_method, customer_name, notes, session["user_id"])).fetchone()["id"]

            for product, qty, unit_type, base_qty, price, line_total in line_items:
                display_name = f"{product['name']} ({unit_label(unit_type)})"
                conn.execute("INSERT INTO sale_items (sale_id, product_id, product_name, quantity, unit_type, base_quantity, unit_price, line_total) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (sale_id, product["id"], display_name, qty, unit_type, base_qty, price, line_total))
                result = deduct_stock(product, unit_type, qty)
                if result is None:
                    raise CheckoutError(f"Insufficient stock for {product['name']}")

                stock_singles, stock_boxes, stock_rows, new_stock = result
                conn.execute("UPDATE products SET stock = ?, stock_singles = ?, stock_boxes = ?, stock_rows = ?, updated_at = datetime('now') WHERE id = ?", (new_stock, stock_singles, stock_boxes, stock_rows, product["id"]))
                conn.execute("INSERT INTO inventory_logs (product_id, change_amount, previous_stock, new_stock, reason, created_by) VALUES (?, ?, ?, ?, ?, ?)", (product["id"], -base_qty, product["stock"], new_stock, f"Sale {sale_number}", session["user_id"]))

        return jsonify({"success": True, "sale_id": sale_id, "sale_number": sale_number, "total": total})
    except CheckoutError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500

def _resolve_window():
    from_raw = request.args.get("from", "").strip()
    to_raw = request.args.get("to", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    start = _parse_log_datetime(from_raw) if from_raw else ""
    end = _parse_log_datetime(to_raw) if to_raw else ""
    error = None
    if start is None or end is None:
        error = "Enter a valid date and time."
        start, end, from_raw, to_raw = "", "", "", ""
    if not start and date_from:
        start = date_from + " 00:00:00" if len(date_from) == 10 else (_parse_log_datetime(date_from) or "")
    if not end and date_to:
        end = date_to + " 23:59:59" if len(date_to) == 10 else (_parse_log_datetime(date_to) or "")
    if start and end and start > end:
        error = "The start date and time must be before the end."
    return start, end, (start[:16] if start else ""), (end[:16] if end else ""), error


@app.route("/sales")
@login_required
@admin_required
def sales_history():
    start, end, from_value, to_value, window_error = _resolve_window()
    if window_error:
        flash(window_error, "error")
    payment_method = request.args.get("payment_method", "").strip().lower()
    is_admin = session.get("role") == "admin"

    with get_db() as conn:
        params = []
        clauses = []
        if not is_admin:
            clauses.append("s.created_by = ?")
            params.append(session["user_id"])
        if start:
            clauses.append("s.created_at >= ?")
            params.append(start)
        if end:
            clauses.append("s.created_at <= ?")
            params.append(end)
        if payment_method:
            clauses.append("LOWER(s.payment_method) = ?")
            params.append(payment_method)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sales = conn.execute(
            f"""
            SELECT s.*, u.username, u.full_name,
                   (SELECT COUNT(*) FROM sale_items si WHERE si.sale_id = s.id) AS item_count
            FROM sales s
            JOIN users u ON u.id = s.created_by
            {where}
            ORDER BY s.created_at DESC
            """,
            params,
        ).fetchall()

        if is_admin and not (start or end):
            period_revenue = fetch_dashboard_revenue(conn)
        elif is_admin:
            period_revenue = fetch_revenue_between(
                conn, start or None, end or None, payment_method=payment_method or None
            )
            period_revenue["date_from"] = from_value
            period_revenue["date_to"] = to_value
        else:
            period_revenue = None

        payment_scope = None if is_admin else session["user_id"]
        payment_history = fetch_revenue_between(conn, start or None, end or None, payment_scope)
        expense_total = 0.0
        if is_admin:
            expense_clauses = []
            expense_params = []
            if start:
                expense_clauses.append("spent_at >= ?")
                expense_params.append(start)
            if end:
                expense_clauses.append("spent_at <= ?")
                expense_params.append(end)
            expense_where = f"WHERE {' AND '.join(expense_clauses)}" if expense_clauses else ""
            expense_row = conn.execute(
                f"SELECT COALESCE(SUM(amount), 0) AS total FROM expenditures {expense_where}",
                expense_params,
            ).fetchone()
            expense_total = float(expense_row["total"])

    shown_revenue = sum(float(sale["total_amount"]) for sale in sales)
    return render_template(
        "sales.html",
        sales=sales,
        is_admin=is_admin,
        date_from=start,
        date_to=end,
        from_value=from_value,
        to_value=to_value,
        payment_method=payment_method,
        period_revenue=period_revenue,
        payment_history=payment_history,
        shown_revenue=shown_revenue,
        expense_total=expense_total,
        filtered=bool(start or end or payment_method),
    )

@app.route("/sales/<int:sale_id>")
@login_required
def sale_detail(sale_id):
    with get_db() as conn:
        sale = conn.execute("SELECT s.*, u.username, u.full_name FROM sales s JOIN users u ON u.id = s.created_by WHERE s.id = ?", (sale_id,)).fetchone()
        if not sale:
            flash("Sale not found.", "error")
            return redirect(url_for("receipts") if session.get("role") == "user" else url_for("sales_history"))
        if session.get("role") == "user" and sale["created_by"] != session["user_id"]:
            flash("You can only view your own sales.", "error")
            return redirect(url_for("receipts"))
        items = conn.execute("SELECT * FROM sale_items WHERE sale_id = ? ORDER BY id", (sale_id,)).fetchall()
    return render_template("sale_detail.html", sale=sale, items=items, is_admin=session.get("role") == "admin")

@app.route("/sales/<int:sale_id>/receipt")
@login_required
def sale_receipt(sale_id):
    with get_db() as conn:
        sale = conn.execute("SELECT s.*, u.username, u.full_name FROM sales s JOIN users u ON u.id = s.created_by WHERE s.id = ?", (sale_id,)).fetchone()
        if not sale:
            flash("Sale not found.", "error")
            return redirect(url_for("receipts") if session.get("role") == "user" else url_for("sales_history"))
        if session.get("role") == "user" and sale["created_by"] != session["user_id"]:
            flash("You can only view your own receipts.", "error")
            return redirect(url_for("receipts"))
        items = conn.execute("SELECT * FROM sale_items WHERE sale_id = ? ORDER BY id", (sale_id,)).fetchall()
    auto_print = request.args.get("print") == "1"
    return render_template("receipt.html", sale=sale, items=items, auto_print=auto_print)


@app.route("/expenditures", methods=["GET", "POST"])
@login_required
@admin_required
def expenditures():
    if request.method == "POST":
        description = request.form.get("description", "").strip()
        category = request.form.get("category", "General").strip() or "General"
        payment_method = request.form.get("payment_method", "cash").strip() or "cash"
        notes = request.form.get("notes", "").strip()
        spent_raw = request.form.get("spent_at", "").strip()
        spent_at = _parse_log_datetime(spent_raw) if spent_raw else ""
        try:
            amount = float(request.form.get("amount", "0") or 0)
        except ValueError:
            amount = -1
        if not description or amount < 0 or spent_at is None:
            flash("Enter a description, amount, and a valid date and time.", "error")
            return redirect(url_for("expenditures"))
        with get_db() as conn:
            if spent_at:
                conn.execute(
                    """
                    INSERT INTO expenditures (description, category, amount, payment_method, spent_at, notes, created_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (description, category, amount, payment_method, spent_at, notes, session["user_id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO expenditures (description, category, amount, payment_method, notes, created_by)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (description, category, amount, payment_method, notes, session["user_id"]),
                )
        flash("Expenditure recorded.", "success")
        return redirect(url_for("expenditures"))

    start, end, from_value, to_value, window_error = _resolve_window()
    if window_error:
        flash(window_error, "error")
    with get_db() as conn:
        clauses = []
        params = []
        if start:
            clauses.append("e.spent_at >= ?")
            params.append(start)
        if end:
            clauses.append("e.spent_at <= ?")
            params.append(end)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT e.*, u.username, u.full_name
            FROM expenditures e
            JOIN users u ON u.id = e.created_by
            {where}
            ORDER BY e.spent_at DESC, e.id DESC
            """,
            params,
        ).fetchall()
        revenue = fetch_revenue_between(conn, start or None, end or None)
    total = sum(float(row["amount"]) for row in rows)
    return render_template(
        "expenditures.html",
        expenditures=rows,
        total=total,
        revenue=revenue["revenue"],
        net=revenue["revenue"] - total,
        from_value=from_value,
        to_value=to_value,
        filtered=bool(start or end),
    )


@app.route("/expenditures/<int:expense_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_expenditure(expense_id):
    with get_db() as conn:
        deleted = conn.execute("DELETE FROM expenditures WHERE id = ? RETURNING id", (expense_id,)).fetchone()
    if not deleted:
        flash("Expenditure not found.", "error")
    else:
        flash("Expenditure removed.", "success")
    return redirect(url_for("expenditures"))


def _parse_log_datetime(raw: str) -> str | None:
    value = raw.strip().replace("T", " ")
    if not value:
        return ""
    if len(value) == 16:
        value += ":00"
    value = value[:19]
    try:
        datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return value

@app.route("/inventory/logs")
@login_required
@admin_required
def inventory_logs():
    from_raw = request.args.get("from", "").strip()
    to_raw = request.args.get("to", "").strip()
    from_dt = _parse_log_datetime(from_raw)
    to_dt = _parse_log_datetime(to_raw)
    if from_dt is None or to_dt is None:
        flash("Enter a valid date and time.", "error")
        from_dt = ""
        to_dt = ""
        from_raw = ""
        to_raw = ""
    elif from_dt and to_dt and from_dt > to_dt:
        flash("The start date and time must be before the end.", "error")

    def _optional_id(raw: str) -> int | None:
        raw = (raw or "").strip()
        if not raw:
            return None
        if not raw.isdigit():
            return None
        return int(raw)

    selected_user = _optional_id(request.args.get("user", ""))
    selected_product = _optional_id(request.args.get("product", ""))

    clauses = []
    params = []
    if from_dt:
        clauses.append("l.created_at >= ?")
        params.append(from_dt)
    if to_dt:
        clauses.append("l.created_at <= ?")
        params.append(to_dt)
    if selected_user is not None:
        clauses.append("l.created_by = ?")
        params.append(selected_user)
    if selected_product is not None:
        clauses.append("l.product_id = ?")
        params.append(selected_product)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with get_db() as conn:
        log_users = conn.execute(
            """
            SELECT DISTINCT u.id, u.username, u.full_name
            FROM users u
            JOIN inventory_logs l ON l.created_by = u.id
            ORDER BY u.full_name, u.username
            """
        ).fetchall()
        log_products = conn.execute(
            """
            SELECT DISTINCT p.id, p.name, p.sku
            FROM products p
            JOIN inventory_logs l ON l.product_id = p.id
            ORDER BY p.name
            """
        ).fetchall()
        logs = conn.execute(f"SELECT l.*, p.name AS product_name, p.sku, u.username, u.full_name FROM inventory_logs l JOIN products p ON p.id = l.product_id JOIN users u ON u.id = l.created_by {where} ORDER BY l.created_at DESC", params).fetchall()
    return render_template(
        "inventory_logs.html",
        logs=logs,
        log_users=log_users,
        log_products=log_products,
        selected_user=selected_user,
        selected_product=selected_product,
        from_value=from_raw.replace("T", " ")[:16],
        to_value=to_raw.replace("T", " ")[:16],
        filtered=bool(clauses),
    )

def _clear_sales_in_range(conn, date_from: str | None, date_to: str | None):
    clauses = []
    params = []
    if date_from:
        if " " in date_from:
            clauses.append("created_at >= ?")
        else:
            clauses.append("date(created_at) >= ?")
        params.append(date_from)
    if date_to:
        if " " in date_to:
            clauses.append("created_at <= ?")
        else:
            clauses.append("date(created_at) <= ?")
        params.append(date_to)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    sales = conn.execute(f"SELECT id, sale_number FROM sales {where}", params).fetchall()
    if not sales:
        return 0

    sale_ids = [s["id"] for s in sales]
    placeholders = ",".join("?" * len(sale_ids))
    conn.execute(f"DELETE FROM sale_items WHERE sale_id IN ({placeholders})", sale_ids)

    for sale in sales:
        conn.execute("DELETE FROM inventory_logs WHERE reason = ?", (f"Sale {sale['sale_number']}",))

    conn.execute(f"DELETE FROM sales {where}", params)
    return len(sales)

def _delete_sale(conn, sale_id: int) -> bool:
    sale = conn.execute("SELECT id, sale_number FROM sales WHERE id = ?", (sale_id,)).fetchone()
    if not sale:
        return False

    conn.execute("DELETE FROM sale_items WHERE sale_id = ?", (sale_id,))
    conn.execute("DELETE FROM inventory_logs WHERE reason = ?", (f"Sale {sale['sale_number']}",))
    conn.execute("DELETE FROM sales WHERE id = ?", (sale_id,))
    return True

@app.route("/admin/sales/clear-all", methods=["POST"])
@login_required
@admin_required
def admin_clear_all_sales():
    confirm = request.form.get("confirm_text", "").strip().upper()
    if confirm != "CLEAR ALL":
        flash('Type CLEAR ALL to permanently delete every sale and receipt.', "error")
        return redirect(url_for("sales_history"))

    try:
        with get_db() as conn:
            deleted = _clear_sales_in_range(conn, None, None)
    except Exception:
        flash("Could not clear sales records. Please try again.", "error")
        return redirect(url_for("sales_history"))

    flash(f"All sales records cleared ({deleted} sales removed).", "success")
    return redirect(url_for("sales_history"))

@app.route("/admin/sales/clear-range", methods=["POST"])
@login_required
@admin_required
def admin_clear_sales_range():
    date_from = request.form.get("date_from", "").strip()
    date_to = request.form.get("date_to", "").strip()
    confirm = request.form.get("confirm_text", "").strip().upper()

    if not date_from and not date_to:
        flash("Select a date range to clear.", "error")
        return redirect(url_for("sales_history"))
    if confirm != "CLEAR":
        flash('Type CLEAR to delete sales in the selected date range.', "error")
        return redirect(url_for("sales_history", date_from=date_from, date_to=date_to))

    try:
        with get_db() as conn:
            deleted = _clear_sales_in_range(conn, date_from or None, date_to or None)
    except Exception:
        flash("Could not clear sales for that date range. Please try again.", "error")
        return redirect(url_for("sales_history", date_from=date_from, date_to=date_to))

    flash(f"Removed {deleted} sales from the selected period.", "success")
    return redirect(url_for("sales_history", date_from=date_from, date_to=date_to))

@app.route("/admin/sales/<int:sale_id>/delete", methods=["POST"])
@login_required
@admin_required
def admin_delete_sale(sale_id):
    confirm = request.form.get("confirm_text", "").strip().upper()
    if confirm != "DELETE":
        flash('Type DELETE to remove this sale record.', "error")
        return redirect(url_for("sale_detail", sale_id=sale_id))

    try:
        with get_db() as conn:
            if not _delete_sale(conn, sale_id):
                flash("Sale not found.", "error")
                return redirect(url_for("sales_history"))
    except Exception:
        flash("Could not delete this sale record.", "error")
        return redirect(url_for("sale_detail", sale_id=sale_id))

    flash("Sale record and receipt removed.", "success")
    return redirect(url_for("sales_history"))

@app.route("/admin/users")
@login_required
@admin_required
def admin_users():
    users = list_users()
    viewer_is_system_admin = _viewer_is_system_admin()
    if not viewer_is_system_admin:
        users = [user for user in users if not _is_system_admin_username(user["username"])]
    system_admin_id = None
    if viewer_is_system_admin:
        system_admin_id = next((user["id"] for user in users if _is_system_admin_username(user["username"])), None)
    return render_template(
        "admin_users.html",
        users=users,
        current_username=session.get("username", ""),
        system_admin_id=system_admin_id,
    )

@app.route("/admin/change-username", methods=["POST"])
@login_required
@admin_required
def admin_change_username():
    current_username = request.form.get("current_username", "").strip()
    new_username = request.form.get("new_username", "").strip()

    if not current_username or not new_username:
        flash("Current and new usernames are required.", "error")
        return redirect(url_for("admin_users"))
    if current_username != session.get("username"):
        flash("Current username does not match your account.", "error")
        return redirect(url_for("admin_users"))
    if _viewer_is_system_admin():
        flash("The system admin username cannot be changed.", "error")
        return redirect(url_for("admin_users"))
    if _is_system_admin_username(new_username):
        flash("That username is reserved.", "error")
        return redirect(url_for("admin_users"))
    if new_username.lower() == current_username.lower():
        flash("New username must be different from your current username.", "error")
        return redirect(url_for("admin_users"))
    if username_taken(new_username, exclude_user_id=session["user_id"]):
        flash("That username is already taken.", "error")
        return redirect(url_for("admin_users"))

    update_user_username(session["user_id"], new_username)
    session["username"] = new_username
    flash("Username updated successfully.", "success")
    return redirect(url_for("admin_users"))

@app.route("/admin/change-password", methods=["POST"])
@login_required
@admin_required
def admin_change_password():
    current_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")

    if not current_password or not new_password:
        flash("Current and new passwords are required.", "error")
        return redirect(url_for("admin_users"))
    if len(new_password) < 4:
        flash("New password must be at least 4 characters.", "error")
        return redirect(url_for("admin_users"))
    if new_password != confirm_password:
        flash("New passwords do not match.", "error")
        return redirect(url_for("admin_users"))
    if not verify_user_password(session["user_id"], current_password):
        flash("Current password is incorrect.", "error")
        return redirect(url_for("admin_users"))

    update_user_password(session["user_id"], new_password)
    flash("Admin password updated successfully.", "success")
    return redirect(url_for("admin_users"))

@app.route("/admin/users/add", methods=["POST"])
@login_required
@admin_required
def admin_add_user():
    username = request.form.get("username", "").strip()
    full_name = request.form.get("full_name", "").strip()
    password = request.form.get("password", "")
    confirm = request.form.get("confirm_password", "")
    role = _normalize_role(request.form.get("role", "user"))

    if not username or not password:
        flash("Username and password are required.", "error")
        return redirect(url_for("admin_users"))
    if not role:
        flash("Select a valid role.", "error")
        return redirect(url_for("admin_users"))
    if len(password) < 4:
        flash("Password must be at least 4 characters.", "error")
        return redirect(url_for("admin_users"))
    if password != confirm:
        flash("Passwords do not match.", "error")
        return redirect(url_for("admin_users"))
    if _is_system_admin_username(username):
        flash("That username is reserved.", "error")
        return redirect(url_for("admin_users"))
    if username_taken(username):
        flash("That username is already taken.", "error")
        return redirect(url_for("admin_users"))

    try:
        create_user(username, password, full_name, role=role)
        role_label = "Admin" if role == "admin" else "Staff"
        flash(f"{role_label} user '{username}' created successfully.", "success")
    except Exception:
        flash("Could not create user. Username may already exist.", "error")
    return redirect(url_for("admin_users"))

@app.route("/admin/users/<int:user_id>/edit", methods=["POST"])
@login_required
@admin_required
def admin_edit_user(user_id):
    full_name = request.form.get("full_name", "").strip()
    password = request.form.get("password", "").strip()
    confirm = request.form.get("confirm_password", "").strip()
    role = _normalize_role(request.form.get("role", "user"))
    is_active = 1 if request.form.get("is_active") == "on" else 0

    if not role:
        flash("Select a valid role.", "error")
        return redirect(url_for("admin_users"))

    with get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            flash("User not found.", "error")
            return redirect(url_for("admin_users"))

        if _is_system_admin_username(user["username"]) and not _viewer_is_system_admin():
            flash("That account cannot be changed.", "error")
            return redirect(url_for("admin_users"))
        if _is_system_admin_username(user["username"]) and (role != "admin" or not is_active):
            flash("The system admin account must stay an active admin.", "error")
            return redirect(url_for("admin_users"))

        if user_id == session["user_id"] and not is_active:
            flash("You cannot deactivate your own account.", "error")
            return redirect(url_for("admin_users"))

        if user["role"] == "admin" and is_active == 0:
            if count_active_admins(exclude_user_id=user_id) == 0:
                flash("At least one active admin must remain.", "error")
                return redirect(url_for("admin_users"))

        if user["role"] == "admin" and role != "admin":
            if count_active_admins(exclude_user_id=user_id) == 0:
                flash("At least one active admin must remain.", "error")
                return redirect(url_for("admin_users"))

        if user["role"] == "admin" and role != "admin" and user_id == session["user_id"]:
            flash("You cannot remove your own admin role.", "error")
            return redirect(url_for("admin_users"))

        update_user_details(user_id, full_name=full_name, role=role, is_active=is_active)

        if user_id == session["user_id"] and role != session.get("role"):
            session["role"] = role

    if password:
        if len(password) < 4:
            flash("Password must be at least 4 characters.", "error")
            return redirect(url_for("admin_users"))
        if password != confirm:
            flash("Passwords do not match.", "error")
            return redirect(url_for("admin_users"))
        update_user_password(user_id, password)

    flash(f"User '{user['username']}' updated.", "success")
    return redirect(url_for("admin_users"))

@app.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@login_required
@admin_required
def admin_delete_user(user_id):
    if user_id == session["user_id"]:
        flash("You cannot delete your own account.", "error")
        return redirect(url_for("admin_users"))

    with get_db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            flash("User not found.", "error")
            return redirect(url_for("admin_users"))

        if _is_system_admin_username(user["username"]):
            flash("The system admin account cannot be removed.", "error")
            return redirect(url_for("admin_users"))

        if user["role"] == "admin" and count_active_admins(exclude_user_id=user_id) == 0:
            flash("Cannot remove the last active admin account.", "error")
            return redirect(url_for("admin_users"))

        sale_count = conn.execute("SELECT COUNT(*) AS c FROM sales WHERE created_by = ?", (user_id,)).fetchone()["c"]
        if sale_count > 0:
            conn.execute("UPDATE users SET is_active = 0 WHERE id = ?", (user_id,))
            flash(f"User '{user['username']}' has sales history and was deactivated instead of deleted.", "success")
        else:
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            flash(f"User '{user['username']}' removed.", "success")
    return redirect(url_for("admin_users"))

if __name__ == "__main__":
    init_db()
    app.run(debug=True, host="0.0.0.0", port=5000)
