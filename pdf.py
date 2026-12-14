"""PDF payslip generation with ReportLab."""
import os
from datetime import datetime
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

COMPANY = os.environ.get("COMPANY_NAME", "Acme Technologies Pvt. Ltd.")


def money(x):
    return f"Rs. {x:,.2f}"


def mask_tail(value, keep=4):
    """Show only the last `keep` characters, e.g. 123456789012 -> XXXXXXXX9012."""
    v = (value or "").strip()
    if not v:
        return "-"
    return "X" * max(len(v) - keep, 0) + v[-keep:]


def mask_pan(pan):
    """ABCDE1234F -> XXXXXX234F (last 4 characters only)."""
    return mask_tail(pan, 4)


def build_payslip_pdf(path, payslip_no, emp, p):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"Payslip {payslip_no}", author=COMPANY)
    ss = getSampleStyleSheet()
    title = ParagraphStyle("t", parent=ss["Title"], fontSize=17, spaceAfter=2)
    sub = ParagraphStyle("s", parent=ss["Normal"], alignment=1, textColor=colors.grey, fontSize=9)
    small = ParagraphStyle("sm", parent=ss["Normal"], fontSize=8, textColor=colors.grey)
    navy = colors.HexColor("#1f3a5f")
    light = colors.HexColor("#eef2f7")

    story = [Paragraph(COMPANY, title),
             Paragraph(f"Payslip for {datetime.strptime(p['month'], '%Y-%m').strftime('%B %Y')}", sub),
             Spacer(1, 8 * mm)]

    info = [
        ["Employee", emp["full_name"], "Payslip No.", payslip_no],
        ["Employee ID", emp["emp_code"], "Department", emp["department"] or "-"],
        ["Designation", emp["designation"] or "-", "Date of Joining", emp["date_of_joining"]],
        ["Bank A/C", f"{emp['bank_name'] or '-'} {mask_tail(emp['bank_account'])}", "PAN", mask_pan(emp["pan"])],
        ["Working days", str(p["working_days"]), "Payable days", f"{p['payable_days']:g}"],
        ["LOP days", f"{p['lop_days']:g}", "Status", p["status"] + (f" on {p['paid_on']}" if p["paid_on"] else "")
         + (" (SIMULATED)" if p["payment_mode"] == "Simulated" else "")],
    ]
    t = Table(info, colWidths=[30 * mm, 55 * mm, 30 * mm, 55 * mm])
    t.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"), ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("BACKGROUND", (0, 0), (-1, -1), light), ("GRID", (0, 0), (-1, -1), 0.25, colors.white),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story += [t, Spacer(1, 6 * mm)]

    earn = [("Basic", p["basic"]), ("House Rent Allowance", p["hra"]), ("Dearness Allowance", p["da"]),
            ("Transport Allowance", p["transport"]), ("Medical Allowance", p["medical"]),
            ("Other Allowance", p["other_allowance"])]
    ded = [("Provident Fund", p["pf"]), ("Professional Tax", p["prof_tax"]),
           ("Income Tax (TDS)", p["income_tax"]), ("Loss of Pay", p["lop_deduction"])]
    rows = [["Earnings", "Amount", "Deductions", "Amount"]]
    for i in range(max(len(earn), len(ded))):
        e = earn[i] if i < len(earn) else ("", None)
        d = ded[i] if i < len(ded) else ("", None)
        rows.append([e[0], money(e[1]) if e[1] is not None else "", d[0], money(d[1]) if d[1] is not None else ""])
    rows.append(["Gross Earnings", money(p["gross"]), "Total Deductions", money(p["total_deductions"])])
    et = Table(rows, colWidths=[48 * mm, 37 * mm, 48 * mm, 37 * mm])
    et.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), navy), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("BACKGROUND", (0, -1), (-1, -1), light), ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("ALIGN", (3, 0), (3, -1), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, -2), 0.25, colors.lightgrey), ("BOX", (0, 0), (-1, -1), 0.5, navy),
        ("LINEAFTER", (1, 0), (1, -1), 0.5, colors.lightgrey),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story += [et, Spacer(1, 6 * mm)]

    net = Table([["NET PAY", money(p["net_pay"])]], colWidths=[85 * mm, 85 * mm])
    net.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), navy), ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 12),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"), ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story += [net, Spacer(1, 4 * mm)]
    if p["proration_note"]:
        story += [Paragraph(p["proration_note"].replace("&", "&amp;") + ".", small), Spacer(1, 3 * mm)]
    if p["payment_mode"] == "Simulated":
        story += [Paragraph("DEMO: payment status is simulated; no money was transferred.", small), Spacer(1, 3 * mm)]
    story += [Spacer(1, 6 * mm),
              Paragraph("This is a system-generated payslip and does not require a signature. "
                        f"Generated on {datetime.now().strftime('%d %b %Y %H:%M')}.", small)]
    doc.build(story)
