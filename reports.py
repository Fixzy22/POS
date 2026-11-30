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
