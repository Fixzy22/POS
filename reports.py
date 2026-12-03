from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

BUSINESS_TZ = ZoneInfo("Africa/Accra")


def business_today() -> date:
    return datetime.now(BUSINESS_TZ).date()


def period_bounds():
    today = business_today()
    return {
        "today": today,
        "week_start": today - timedelta(days=today.weekday()),
        "month_start": today.replace(day=1),
    }


def fetch_revenue_between(conn, start: str | None, end: str | None, created_by: int | None = None, payment_method: str | None = None):
    clauses = []
    params = []
    if created_by is not None:
        clauses.append("created_by = ?")
        params.append(created_by)
    if start:
        clauses.append("created_at >= ?")
        params.append(start)
    if end:
        clauses.append("created_at <= ?")
        params.append(end)
    if payment_method:
        clauses.append("LOWER(payment_method) = ?")
        params.append(payment_method)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    row = conn.execute(
        f"""
        SELECT COALESCE(SUM(total_amount), 0) AS revenue,
               COUNT(*) AS transactions
        FROM sales
        {where}
        """,
        params,
    ).fetchone()
    methods = conn.execute(
        f"""
        SELECT payment_method,
               COUNT(*) AS transactions,
               COALESCE(SUM(total_amount), 0) AS revenue
        FROM sales
        {where}
        GROUP BY payment_method
        ORDER BY revenue DESC, payment_method
        """,
        params,
    ).fetchall()
    return {
        "revenue": float(row["revenue"]),
        "transactions": int(row["transactions"]),
        "payments": [
            {
                "method": (method["payment_method"] or "cash"),
                "transactions": int(method["transactions"]),
                "revenue": float(method["revenue"]),
            }
            for method in methods
        ],
    }


def fetch_revenue(conn, start: date, end: date):
    row = conn.execute(
        """
        SELECT COALESCE(SUM(total_amount), 0) AS revenue,
               COUNT(*) AS transactions
        FROM sales
        WHERE date(created_at) >= ? AND date(created_at) <= ?
        """,
        (start.isoformat(), end.isoformat()),
    ).fetchone()
    return {"revenue": float(row["revenue"]), "transactions": int(row["transactions"])}


def fetch_dashboard_revenue(conn):
    bounds = period_bounds()
    today = bounds["today"]
    all_time = conn.execute(
        """
        SELECT COALESCE(SUM(total_amount), 0) AS revenue,
               COUNT(*) AS transactions
        FROM sales
        """
    ).fetchone()
    return {
        "today": fetch_revenue(conn, today, today),
        "week": fetch_revenue(conn, bounds["week_start"], today),
        "month": fetch_revenue(conn, bounds["month_start"], today),
        "all_time": {
            "revenue": float(all_time["revenue"]),
            "transactions": int(all_time["transactions"]),
        },
        "week_start": bounds["week_start"].isoformat(),
        "month_start": bounds["month_start"].isoformat(),
    }
