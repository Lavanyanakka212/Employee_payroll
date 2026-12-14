"""Payroll calculation engine. All rules are documented in policies.json.

All money maths uses ``decimal.Decimal`` and every amount is rounded to whole paise *before* it is
added to a total, so the payslip always reconciles exactly:

    gross            = basic + hra + da + transport + medical + other        (rounded parts)
    total_deductions = pf + prof_tax + income_tax + lop_deduction            (rounded parts)
    net_pay          = gross - total_deductions
"""
import calendar
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

LOP_STATUSES = {"Absent": Decimal(1), "Unpaid Leave": Decimal(1), "Half Day": Decimal("0.5")}
_PAISE = Decimal("0.01")
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)


def D(x):
    """Convert ints/floats/strings (e.g. values read back from SQLite) to Decimal without float noise."""
    return x if isinstance(x, Decimal) else Decimal(str(x))


def q(x):
    """Round to whole paise, half-up."""
    return D(x).quantize(_PAISE, rounding=ROUND_HALF_UP)


def parse_date(s):
    return datetime.strptime(s, "%Y-%m-%d").date()


def month_bounds(month):
    y, m = map(int, month.split("-"))
    last = calendar.monthrange(y, m)[1]
    return date(y, m, 1), date(y, m, last)


def is_working_day(d):
    return d.weekday() != 6  # Monday-Saturday work, Sunday off


def working_dates(month):
    start, end = month_bounds(month)
    return [date(start.year, start.month, d) for d in range(1, end.day + 1)
            if is_working_day(date(start.year, start.month, d))]


def working_days_between(start, end):
    n, d = 0, start
    while d <= end:
        if is_working_day(d):
            n += 1
        d = date.fromordinal(d.toordinal() + 1)
    return n


def r2(x):  # kept for backwards compatibility
    return float(q(x))


def _structure_list(structures):
    """Accept one structure or a list; return them ordered by effective date (later revision wins ties)."""
    if hasattr(structures, "keys"):
        structures = [structures]
    ordered = sorted(structures, key=lambda s: (s["effective_from"] if "effective_from" in s.keys() else "",
                                                s["id"] if "id" in s.keys() else 0))
    by_date = {}
    for s in ordered:
        by_date[s["effective_from"] if "effective_from" in s.keys() else ""] = s
    return [by_date[k] for k in sorted(by_date)]


def compute_payroll(employee, structures, attendance, month):
    """employee: mapping-like row. structures: salary structure row(s) effective on/before month end.
    attendance: iterable of (att_date, status).

    A salary revision that takes effect mid-month is prorated by working days: each working day is paid
    at the rate of the structure in force on that day (POL-12).
    """
    structs = _structure_list(structures)
    wdates = working_dates(month)
    wd = len(wdates)
    doj = parse_date(employee["date_of_joining"])
    status_by_date = {a: s for a, s in attendance}

    # Per-structure segments: working days and LOP days that fall under each structure.
    segs = {}
    for d in wdates:
        idx = 0
        for i, s in enumerate(structs):
            if s["effective_from"] <= d.isoformat():
                idx = i  # days before the first revision use the first structure
        seg = segs.setdefault(idx, {"wd": 0, "lop": _ZERO})
        seg["wd"] += 1
        seg["lop"] += Decimal(1) if d < doj else LOP_STATUSES.get(status_by_date.get(d.isoformat()), _ZERO)
    lop = sum((s["lop"] for s in segs.values()), _ZERO)

    acc = {k: _ZERO for k in ("basic", "hra", "da", "transport", "medical", "other", "lop_ded", "pf", "itax")}
    for idx, seg in segs.items():
        s = structs[idx]
        basic = D(s["basic"])
        hra, da = basic * D(s["hra_pct"]) / _HUNDRED, basic * D(s["da_pct"]) / _HUNDRED
        parts = {"basic": basic, "hra": hra, "da": da, "transport": D(s["transport"]),
                 "medical": D(s["medical"]), "other": D(s["other_allowance"])}
        gross_full = sum(parts.values(), _ZERO)
        w = Decimal(seg["wd"]) / Decimal(wd)
        for k, v in parts.items():
            acc[k] += v * w
        lop_ded_i = gross_full / wd * seg["lop"]
        pf_i = basic * D(s["pf_pct"]) / _HUNDRED * w
        acc["lop_ded"] += lop_ded_i
        acc["pf"] += pf_i
        acc["itax"] += max(_ZERO, gross_full * w - lop_ded_i - pf_i) * D(s["tax_pct"]) / _HUNDRED

    # Round every component to paise first, then total the rounded parts (so the slip reconciles).
    basic, hra, da = q(acc["basic"]), q(acc["hra"]), q(acc["da"])
    transport, medical, other = q(acc["transport"]), q(acc["medical"]), q(acc["other"])
    gross = basic + hra + da + transport + medical + other
    lop_ded, pf, itax = q(acc["lop_ded"]), q(acc["pf"]), q(acc["itax"])
    ptax = q(structs[-1]["prof_tax"])  # fixed monthly amount of the structure in force at month end

    payable = Decimal(wd) - min(lop, Decimal(wd))
    review_flag, review_reason = 0, None
    if wd == 0 or payable == 0:
        # POL-13: nothing was earned this month, so nothing is withheld either.
        lop_ded, pf, ptax, itax = gross, _ZERO, _ZERO, _ZERO
        review_flag = 1
        review_reason = ("Zero payable days: no salary is payable and PF, professional tax and income tax "
                         "are waived for the month. HR must confirm before the record is closed.")
    total_ded = pf + ptax + itax + lop_ded
    net = gross - total_ded
    if net < 0:
        review_flag = 1
        review_reason = (f"Negative net pay (Rs. {net:,.2f}): fixed deductions exceed the pay earned. "
                         "HR must resolve this (check attendance / salary structure) before payment.")

    note = None
    if len(segs) > 1:
        note = "Salary revision prorated by working days: " + "; ".join(
            f"{structs[i]['effective_from']} structure for {s['wd']} of {wd} working days"
            for i, s in sorted(segs.items()))

    return {
        "working_days": wd, "payable_days": float(payable), "lop_days": float(min(lop, Decimal(wd))),
        "basic": float(basic), "hra": float(hra), "da": float(da), "transport": float(transport),
        "medical": float(medical), "other_allowance": float(other), "gross": float(gross),
        "pf": float(pf), "prof_tax": float(ptax), "income_tax": float(itax), "lop_deduction": float(lop_ded),
        "total_deductions": float(total_ded), "net_pay": float(net),
        "review_flag": review_flag, "review_reason": review_reason, "proration_note": note,
        "structure_id": structs[max(segs)]["id"] if "id" in structs[0].keys() else None,
    }


def structure_for_month(conn, employee_id, month):
    """The structure in force at the end of the month (used for display)."""
    _, end = month_bounds(month)
    return conn.execute(
        """SELECT * FROM Salary_Structure WHERE employee_id=? AND effective_from<=?
           ORDER BY effective_from DESC, id DESC LIMIT 1""",
        (employee_id, end.isoformat()),
    ).fetchone()


def structures_for_month(conn, employee_id, month):
    _, end = month_bounds(month)
    return conn.execute(
        "SELECT * FROM Salary_Structure WHERE employee_id=? AND effective_from<=? ORDER BY effective_from, id",
        (employee_id, end.isoformat()),
    ).fetchall()


def run_for_employee(conn, employee, month):
    """Calculate and upsert payroll. Returns ('ok'|'paid'|'no_structure'|'not_joined', payroll_id).

    Paid payroll is never touched: re-running payroll leaves it exactly as it was.
    """
    start, end = month_bounds(month)
    if parse_date(employee["date_of_joining"]) > end:
        return "not_joined", None
    existing = conn.execute("SELECT id, status FROM Payroll WHERE employee_id=? AND month=?",
                            (employee["id"], month)).fetchone()
    if existing and existing["status"] == "Paid":
        return "paid", existing["id"]
    structures = structures_for_month(conn, employee["id"], month)
    if not structures:
        return "no_structure", None
    att = [(r["att_date"], r["status"]) for r in conn.execute(
        "SELECT att_date, status FROM Attendance WHERE employee_id=? AND att_date BETWEEN ? AND ?",
        (employee["id"], start.isoformat(), end.isoformat()))]
    c = compute_payroll(employee, structures, att, month)
    cols = ["working_days", "payable_days", "lop_days", "basic", "hra", "da", "transport", "medical",
            "other_allowance", "gross", "pf", "prof_tax", "income_tax", "lop_deduction",
            "total_deductions", "net_pay", "review_flag", "review_reason", "proration_note"]
    if existing:
        sets = ", ".join(f"{k}=?" for k in cols)
        # A recalculation invalidates any earlier HR acknowledgement of a review flag.
        conn.execute(f"UPDATE Payroll SET structure_id=?, {sets}, review_ack_by=NULL, review_ack_at=NULL, "
                     "generated_at=datetime('now') WHERE id=? AND status!='Paid'",
                     [c["structure_id"]] + [c[k] for k in cols] + [existing["id"]])
        return "ok", existing["id"]
    cur = conn.execute(
        f"INSERT INTO Payroll (employee_id, month, structure_id, {', '.join(cols)}) "
        f"VALUES (?,?,?,{', '.join('?' * len(cols))})",
        [employee["id"], month, c["structure_id"]] + [c[k] for k in cols])
    return "ok", cur.lastrowid
