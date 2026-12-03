import io
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Font
from fpdf import FPDF

from reports import BUSINESS_TZ


def money(value) -> str:
    return f"GHS {float(value or 0):.2f}"


def when(value) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(BUSINESS_TZ)
        return value.strftime("%Y-%m-%d %H:%M")
    text = str(value or "").replace("T", " ")
    return text[:16]


def _totals(months):
    revenue = sum(month["revenue"] for month in months)
    expenditure = sum(month["expenditure"] for month in months)
    return revenue, expenditure, revenue - expenditure


def build_workbook(company, period, months, payments, sales, expenses) -> bytes:
    revenue, expenditure, net = _totals(months)
    book = Workbook()
    summary = book.active
    summary.title = "Summary"
    summary["A1"] = company
    summary["A1"].font = Font(bold=True, size=14)
    summary["A2"] = period
    rows = [
        ("Revenue", revenue),
        ("Expenditure", expenditure),
        ("Net", net),
        ("Result", "Even" if abs(net) < 0.005 else ("Loss" if net < 0 else "Profit")),
    ]
    if len(months) >= 2 and months[-2]["revenue"]:
        rows.append(("Latest growth", f"{months[-1]['change']}%"))
    summary.append([])
    for label, value in rows:
        summary.append([label, value if isinstance(value, str) else round(value, 2)])

    performance = book.create_sheet("Monthly")
    performance.append(["Month", "Revenue", "Sales", "Expenditure", "Net", "Result", "Compared with previous month"])
    for month in months:
        performance.append([
            month["month"], month["revenue"], month["transactions"], month["expenditure"],
            month["net"], month["standing"], month["growth"] if month["change"] is None else f"{month['growth']} ({month['change']}%)",
        ])

    methods = book.create_sheet("Payments")
    methods.append(["Method", "Payments", "Revenue"])
    for payment in payments:
        methods.append([payment["method"], payment["transactions"], payment["revenue"]])

    sale_sheet = book.create_sheet("Sales")
    sale_sheet.append(["Sale", "When", "Customer", "Cashier", "Payment", "Total"])
    for sale in sales:
        cashier = sale["full_name"] or sale["username"]
        sale_sheet.append([
            sale["sale_number"], when(sale["created_at"]), sale["customer_name"] or "",
            cashier, sale["payment_method"], float(sale["total_amount"]),
        ])

    spend = book.create_sheet("Expenditures")
    spend.append(["When", "Description", "Category", "Payment", "Amount", "Recorded by"])
    for item in expenses:
        spend.append([
            when(item["spent_at"]), item["description"], item["category"],
            item["payment_method"], float(item["amount"]), item["full_name"] or item["username"],
        ])

    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def build_pdf(company, period, months, payments) -> bytes:
    revenue, expenditure, net = _totals(months)
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, company, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=11)
    pdf.cell(0, 7, "Revenue, expenditure and result", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 7, period, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    result = "Even" if abs(net) < 0.005 else ("Loss" if net < 0 else "Profit")
    for line in (
        f"Revenue: {money(revenue)}",
        f"Expenditure: {money(expenditure)}",
        f"Net: {money(net)} ({result})",
    ):
        pdf.cell(0, 7, line, new_x="LMARGIN", new_y="NEXT")
    if len(months) >= 2 and months[-1]["change"] is not None:
        pdf.cell(0, 7, f"Latest month growth: {months[-1]['change']}%", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(3)
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, "Month by month", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "B", 9)
    widths = (28, 32, 32, 32, 28, 38)
    for heading, width in zip(("Month", "Revenue", "Spent", "Net", "Result", "Change"), widths):
        pdf.cell(width, 7, heading, border=1)
    pdf.ln()
    pdf.set_font("Helvetica", size=9)
    for month in months:
        change = month["growth"] if month["change"] is None else f"{month['change']}%"
        values = (
            month["month"], money(month["revenue"]), money(month["expenditure"]),
            money(month["net"]), month["standing"], change,
        )
        for value, width in zip(values, widths):
            pdf.cell(width, 7, str(value), border=1)
        pdf.ln()

    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, "Payments", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=10)
    for payment in payments:
        pdf.cell(0, 7, f"{payment['method'].title()}: {money(payment['revenue'])} ({payment['transactions']} payments)", new_x="LMARGIN", new_y="NEXT")
    if not payments:
        pdf.cell(0, 7, "No payments in this period.", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
