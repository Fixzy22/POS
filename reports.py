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


def _month_key(column: str) -> str:
    return f"to_char(date_trunc('month', {column}), 'YYYY-MM')"


def fetch_monthly_performance(conn, start: str | None = None, end: str | None = None):
    def grouped(table, amount_column, moment_column):
        clauses = []
        params = []
        if start:
            clauses.append(f"{moment_column} >= ?")
            params.append(start)
        if end:
            clauses.append(f"{moment_column} <= ?")
            params.append(end)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return conn.execute(
            f"""
            SELECT {_month_key(moment_column)} AS month,
                   COALESCE(SUM({amount_column}), 0) AS amount,
                   COUNT(*) AS entries
            FROM {table}
            {where}
            GROUP BY 1
            ORDER BY 1
            """,
            params,
        ).fetchall()

    sales_rows = {row["month"]: row for row in grouped("sales", "total_amount", "created_at")}
    expense_rows = {row["month"]: row for row in grouped("expenditures", "amount", "spent_at")}
    months = []
    previous_revenue = None
    for month in sorted(set(sales_rows) | set(expense_rows)):
        revenue = float(sales_rows.get(month, {}).get("amount", 0) or 0) if month in sales_rows else 0.0
        transactions = int(sales_rows[month]["entries"]) if month in sales_rows else 0
        expenditure = float(expense_rows[month]["amount"] or 0) if month in expense_rows else 0.0
        net = round(revenue - expenditure, 2)
        if abs(net) < 0.005:
            standing = "Even"
        elif net < 0:
            standing = "Loss"
        else:
            standing = "Profit"
        if previous_revenue is None:
            growth = "First month"
        elif revenue > previous_revenue:
            growth = "Growth"
        elif revenue < previous_revenue:
            growth = "Decline"
        else:
            growth = "Flat"
        change = None if not previous_revenue else round((revenue - previous_revenue) / previous_revenue * 100, 1)
        months.append({
            "month": month,
            "revenue": round(revenue, 2),
            "transactions": transactions,
            "expenditure": round(expenditure, 2),
            "net": net,
            "standing": standing,
            "growth": growth,
            "change": change,
        })
        previous_revenue = revenue
    return months
