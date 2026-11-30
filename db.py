import os
from contextlib import contextmanager

import psycopg2
from psycopg2.errors import DuplicateColumn
from psycopg2.extras import RealDictCursor
from werkzeug.security import check_password_hash, generate_password_hash

from config import ADMIN_PASSWORD, ADMIN_USERNAME

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


PRODUCT_MIGRATIONS = [
    "ALTER TABLE products ADD COLUMN price_box DOUBLE PRECISION NOT NULL DEFAULT 0",
    "ALTER TABLE products ADD COLUMN price_row DOUBLE PRECISION NOT NULL DEFAULT 0",
    "ALTER TABLE products ADD COLUMN units_per_box INTEGER NOT NULL DEFAULT 12",
    "ALTER TABLE products ADD COLUMN units_per_row INTEGER NOT NULL DEFAULT 72",
    "ALTER TABLE sales ADD COLUMN customer_name TEXT DEFAULT ''",
    "ALTER TABLE sale_items ADD COLUMN unit_type TEXT NOT NULL DEFAULT 'single'",
    "ALTER TABLE sale_items ADD COLUMN base_quantity INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE users ADD COLUMN full_name TEXT DEFAULT ''",
    "ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE products ADD COLUMN stock_singles INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE products ADD COLUMN stock_boxes INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE products ADD COLUMN stock_rows INTEGER NOT NULL DEFAULT 0",
]


def database_url(direct: bool = False) -> str:
    if direct:
        url = os.environ.get("DATABASE_URL_DIRECT", "").strip()
        if not url:
            # Fallback: try removing -pooler from the main URL
            url = os.environ.get("DATABASE_URL", "").strip()
            url = url.replace("-pooler", "")
    else:
        url = os.environ.get("DATABASE_URL", "").strip()

    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Add your Neon connection string to the environment."
        )
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    url = url.replace("&channel_binding=require", "").replace("?channel_binding=require&", "?").replace("?channel_binding=require", "")
    return url


class PgConnection:
    """Small wrapper so existing queries can keep using SQLite-style '?' placeholders."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, query, params=None):
        query = query.replace("datetime('now')", "NOW()")
        query = query.replace("?", "%s")
        cur = self._conn.cursor()
        cur.execute(query, params)
        return cur

    def executescript(self, script):
        cur = self._conn.cursor()
        for statement in script.split(";"):
            statement = statement.strip()
            if statement:
                cur.execute(statement)
        return self

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def get_connection(direct: bool = False):
    conn = psycopg2.connect(
        database_url(direct=direct),
        cursor_factory=RealDictCursor,
        connect_timeout=15,
    )
    wrapped = PgConnection(conn)
    wrapped.execute("SET TIME ZONE 'Africa/Accra'")
    return wrapped


@contextmanager
def get_db(direct: bool = False):
    conn = get_connection(direct=direct)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_columns(conn):
    for statement in PRODUCT_MIGRATIONS:
        try:
            conn.execute("SAVEPOINT col_migrate")
            conn.execute(statement)
            conn.execute("RELEASE SAVEPOINT col_migrate")
        except DuplicateColumn:
            conn.execute("ROLLBACK TO SAVEPOINT col_migrate")

    conn.execute(
        """
        UPDATE products SET price_box = price * units_per_box
        WHERE price_box = 0 AND units_per_box > 0
        """
    )
    conn.execute(
        """
        UPDATE products SET price_row = price * units_per_row
        WHERE price_row = 0 AND units_per_row > 0
        """
    )
    conn.execute(
        "UPDATE sale_items SET base_quantity = quantity WHERE base_quantity IS NULL OR base_quantity = 0"
    )
    conn.execute(
        """
        UPDATE products
        SET stock_singles = stock
        WHERE stock > 0
          AND stock_singles = 0
          AND stock_boxes = 0
          AND stock_rows = 0
        """
    )


def _ensure_admin_user(conn):
    password_hash = generate_password_hash(ADMIN_PASSWORD)
    yoky = conn.execute(
        "SELECT id FROM users WHERE username = ?", (ADMIN_USERNAME,)
    ).fetchone()
    if yoky:
        conn.execute(
            "UPDATE users SET role = 'admin' WHERE username = ?",
            (ADMIN_USERNAME,),
        )
        return

    old_admin = conn.execute(
        "SELECT id FROM users WHERE username = ?", ("admin",)
    ).fetchone()
    if old_admin:
        conn.execute(
            "UPDATE users SET username = ?, password_hash = ?, role = 'admin' WHERE id = ?",
            (ADMIN_USERNAME, password_hash, old_admin["id"]),
        )
        return

    user_count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    if user_count == 0:
        conn.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
            (ADMIN_USERNAME, password_hash, "admin"),
        )


def init_db():
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                full_name TEXT DEFAULT '',
                role TEXT NOT NULL DEFAULT 'user',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS products (
                id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                sku TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                price DOUBLE PRECISION NOT NULL CHECK(price >= 0),
                price_box DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK(price_box >= 0),
                price_row DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK(price_row >= 0),
                cost DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK(cost >= 0),
                stock INTEGER NOT NULL DEFAULT 0 CHECK(stock >= 0),
                units_per_box INTEGER NOT NULL DEFAULT 12,
                units_per_row INTEGER NOT NULL DEFAULT 72,
                low_stock_threshold INTEGER NOT NULL DEFAULT 5,
                category TEXT DEFAULT 'Spices',
                is_active INTEGER NOT NULL DEFAULT 1,
                stock_singles INTEGER NOT NULL DEFAULT 0,
                stock_boxes INTEGER NOT NULL DEFAULT 0,
                stock_rows INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS sales (
                id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                sale_number TEXT UNIQUE NOT NULL,
                total_amount DOUBLE PRECISION NOT NULL,
                payment_method TEXT NOT NULL DEFAULT 'cash',
                customer_name TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                created_by INTEGER NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                FOREIGN KEY (created_by) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS sale_items (
                id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                sale_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                product_name TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK(quantity > 0),
                unit_type TEXT NOT NULL DEFAULT 'single',
                base_quantity INTEGER NOT NULL DEFAULT 1,
                unit_price DOUBLE PRECISION NOT NULL,
                line_total DOUBLE PRECISION NOT NULL,
                FOREIGN KEY (sale_id) REFERENCES sales(id) ON DELETE CASCADE,
                FOREIGN KEY (product_id) REFERENCES products(id)
            );

            CREATE TABLE IF NOT EXISTS inventory_logs (
                id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                product_id INTEGER NOT NULL,
                change_amount INTEGER NOT NULL,
                previous_stock INTEGER NOT NULL,
                new_stock INTEGER NOT NULL,
                reason TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                FOREIGN KEY (product_id) REFERENCES products(id),
                FOREIGN KEY (created_by) REFERENCES users(id)
            );
            """
        )

        _migrate_columns(conn)
        _ensure_admin_user(conn)

        product_count = conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"]
        if product_count == 0 and os.environ.get("SEED_SAMPLE_PRODUCTS", "").strip() == "1":
            sample_products = [
                ("YOKY-001", "Curry Powder", "Premium blend 50g sachet", 2.50, 28.00, 150.00, 1.20, 12, 72, 200, "Ground Spices", 50),
                ("YOKY-002", "Paprika", "Sweet paprika 40g sachet", 2.00, 22.00, 120.00, 0.90, 12, 72, 180, "Ground Spices", 40),
                ("YOKY-003", "Black Pepper Whole", "Whole peppercorns 100g", 4.50, 48.00, 270.00, 2.50, 12, 72, 120, "Whole Spices", 30),
                ("YOKY-004", "Cinnamon Sticks", "Ceylon cinnamon 20-pack", 3.75, 40.00, 225.00, 2.00, 12, 72, 90, "Whole Spices", 25),
                ("YOKY-005", "Mixed Spice Blend", "All-purpose seasoning 60g", 3.25, 35.00, 200.00, 1.80, 12, 72, 150, "Blends", 35),
            ]
            for sku, name, desc, price, price_box, price_row, cost, upb, upr, stock, category, low in sample_products:
                conn.execute(
                    """
                    INSERT INTO products (
                        sku, name, description, price, price_box, price_row, cost, stock,
                        stock_singles, stock_boxes, stock_rows,
                        units_per_box, units_per_row, category, low_stock_threshold
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
                    """,
                    (sku, name, desc, price, price_box, price_row, cost, stock, stock, upb, upr, category, low),
                )


def verify_user(username: str, password: str):
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE username = ? AND is_active = 1", (username,)
        ).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            return dict(user)
    return None


def create_user(username: str, password: str, full_name: str = "", role: str = "user"):
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        conn.execute(
            """
            INSERT INTO users (username, password_hash, full_name, role, is_active)
            VALUES (?, ?, ?, ?, 1)
            """,
            (username, generate_password_hash(password), full_name, role),
        )


def update_user_password(user_id: int, password: str):
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (generate_password_hash(password), user_id),
        )


def username_taken(username: str, exclude_user_id: int | None = None) -> bool:
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        if exclude_user_id:
            row = conn.execute(
                "SELECT id FROM users WHERE username = ? AND id != ?",
                (username, exclude_user_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT id FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        return row is not None


def count_active_admins(exclude_user_id: int | None = None) -> int:
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        if exclude_user_id:
            row = conn.execute(
                """
                SELECT COUNT(*) AS c FROM users
                WHERE role = 'admin' AND is_active = 1 AND id != ?
                """,
                (exclude_user_id,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE role = 'admin' AND is_active = 1"
            ).fetchone()
        return row["c"]


def update_user_username(user_id: int, username: str):
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        conn.execute(
            "UPDATE users SET username = ? WHERE id = ?",
            (username, user_id),
        )


def update_user_details(
    user_id: int,
    *,
    full_name: str | None = None,
    role: str | None = None,
    is_active: int | None = None,
):
    fields = []
    values = []
    if full_name is not None:
        fields.append("full_name = ?")
        values.append(full_name)
    if role is not None:
        fields.append("role = ?")
        values.append(role)
    if is_active is not None:
        fields.append("is_active = ?")
        values.append(is_active)
    if not fields:
        return
    values.append(user_id)
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        conn.execute(
            f"UPDATE users SET {', '.join(fields)} WHERE id = ?",
            values,
        )


def verify_user_password(user_id: int, password: str) -> bool:
    user = get_user_by_id(user_id)
    if not user:
        return False
    return check_password_hash(user["password_hash"], password)


def list_users():
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        return conn.execute(
            "SELECT id, username, full_name, role, is_active, created_at FROM users ORDER BY role, username"
        ).fetchall()


def get_user_by_id(user_id: int):
    with get_db(direct=True or os.environ.get("DIRECT_DB", "").strip() == "1") as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(user) if user else None
