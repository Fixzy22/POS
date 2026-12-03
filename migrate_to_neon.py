"""Copy an existing SQLite pos.db into Neon.

Usage:
  1. Download /var/data/pos.db from the Render service (Shell or a one-off scp).
  2. Put it next to this script as pos.db, or set SQLITE_DB to its path.
  3. Put DATABASE_URL in .env (Neon connection string, sslmode=require).
  4. python migrate_to_neon.py

The script replaces Neon rows for users, products, sales, sale_items, and
inventory_logs. Run it before the Vercel app is used, or accept that this
overwrites whatever is already in Neon.
"""

import os
import sqlite3

import psycopg2
from psycopg2.extras import RealDictCursor, execute_values

from db import database_url, init_db

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

SQLITE_DB = os.environ.get("SQLITE_DB", "pos.db")
TABLES = ("users", "products", "sales", "sale_items", "inventory_logs")


def main():
    if not os.path.exists(SQLITE_DB):
        raise SystemExit(
            f"SQLite file not found: {SQLITE_DB}\n"
            "Download /var/data/pos.db from Render and set SQLITE_DB if it lives elsewhere."
        )

    print("Creating Neon tables...", flush=True)
    init_db()

    sqlite_conn = sqlite3.connect(SQLITE_DB)
    sqlite_conn.row_factory = sqlite3.Row
    # Bulk copy uses the direct Neon host. The pooled host is for the web app.
    direct_url = database_url().replace("-pooler", "")
    pg_conn = psycopg2.connect(direct_url, cursor_factory=RealDictCursor)
    pg_conn.autocommit = False
    try:
        with pg_conn.cursor() as cur:
            cur.execute(
                "TRUNCATE inventory_logs, sale_items, sales, products, users RESTART IDENTITY CASCADE"
            )
            for table in TABLES:
                rows = sqlite_conn.execute(f"SELECT * FROM {table}").fetchall()
                if not rows:
                    print(f"{table}: no rows")
                    continue

                cur.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = %s
                    """,
                    (table,),
                )
                pg_columns = {row["column_name"] for row in cur.fetchall()}
                columns = [name for name in rows[0].keys() if name in pg_columns]
                if not columns:
                    print(f"{table}: no shared columns, skipped")
                    continue

                col_sql = ", ".join(f'"{name}"' for name in columns)
                payload = [tuple(row[name] for name in columns) for row in rows]
                execute_values(
                    cur,
                    f'INSERT INTO "{table}" ({col_sql}) VALUES %s',
                    payload,
                    page_size=500,
                )
                cur.execute(f'SELECT COALESCE(MAX(id), 0) AS max_id FROM "{table}"')
                max_id = cur.fetchone()["max_id"]
                if max_id:
                    cur.execute(
                        "SELECT setval(pg_get_serial_sequence(%s, 'id'), %s)",
                        (table, max_id),
                    )
                print(f"{table}: inserted {len(rows)} rows", flush=True)
        pg_conn.commit()
    except Exception:
        pg_conn.rollback()
        raise
    finally:
        pg_conn.close()
        sqlite_conn.close()

    init_db()
    print("Migration completed.")


if __name__ == "__main__":
    main()
