import calendar
import os
import re
import secrets
from datetime import date, datetime
from decimal import Decimal
from functools import wraps

from flask import (Flask, abort, flash, g, redirect, render_template, request, send_file,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import db
import explain as ex
import payroll as pr
from pdf import build_payslip_pdf

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PAYSLIP_DIR = os.path.join(BASE_DIR, "payslips")
STATUSES = ["Present", "Absent", "Half Day", "Paid Leave", "Unpaid Leave"]

# DEMO_MODE=1 lets HR record *simulated* payments (clearly labelled) without a bank reference.
DEMO_MODE = os.environ.get("DEMO_MODE") == "1"

_secret = os.environ.get("SECRET_KEY", "")
if len(_secret) < 32:
    # No (valid) SECRET_KEY given: create a unique random one for THIS installation and keep it in a
    # git-ignored file, so sessions survive restarts and no key is ever shared between deployments.
    _key_file = os.environ.get("SECRET_KEY_FILE", os.path.join(BASE_DIR, ".secret_key"))
    if os.path.exists(_key_file):
        _secret = open(_key_file).read().strip()
    if len(_secret) < 32:
        _secret = secrets.token_hex(32)
        with open(_key_file, "w") as _f:
            _f.write(_secret)
        try:
            os.chmod(_key_file, 0o600)
        except OSError:
            pass

app = Flask(__name__)
app.config["SECRET_KEY"] = _secret
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
app.teardown_appcontext(db.close_db)

# Demo data is opt-in (SEED_DEMO_DATA=1). Otherwise create an HR login with: python init_db.py --create-hr NAME
db.init_db(seed=os.environ.get("SEED_DEMO_DATA") == "1")
with db.connect() as _c:
    if not _c.execute("SELECT 1 FROM Users LIMIT 1").fetchone():
        print("No users exist yet. Create an HR login:  python init_db.py --create-hr <username>\n"
              "(or start once with SEED_DEMO_DATA=1 for synthetic demo data).")


# ---------- helpers ----------
@app.template_filter("inr")
def inr_filter(x):
    return "₹ {:,.2f}".format(x or 0)


@app.template_filter("num")
def num_filter(x):
    return "{:g}".format(x)


@app.template_filter("monthname")
def monthname(m):
    return datetime.strptime(m, "%Y-%m").strftime("%B %Y")


@app.context_processor
def inject():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return {"csrf_token": session["csrf"], "user": g.get("user"), "STATUSES": STATUSES, "DEMO_MODE": DEMO_MODE}


@app.before_request
def load_user():
    g.user = None
    uid = session.get("uid")
    if uid:
        g.user = db.get_db().execute("SELECT * FROM Users WHERE id=? AND active=1", (uid,)).fetchone()
    if request.method == "POST":
        if not secrets.compare_digest(request.form.get("csrf_token", ""), session.get("csrf", "x")):
            abort(400, "Invalid CSRF token")


def login_required(f):
    @wraps(f)
    def w(*a, **k):
        if not g.user:
            return redirect(url_for("login", next=request.path))
        return f(*a, **k)
    return w


def hr_required(f):
    @wraps(f)
    @login_required
    def w(*a, **k):
        if g.user["role"] != "hr":
            abort(403)
        return f(*a, **k)
    return w


def employee_required(f):
    @wraps(f)
    @login_required
    def w(*a, **k):
        if g.user["role"] != "employee" or not g.user["employee_id"]:
            abort(403)
        return f(*a, **k)
    return w


def valid_month(m):
    return bool(m) and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", m) is not None


def current_month():
    return date.today().strftime("%Y-%m")


def get_month():
    m = request.values.get("month") or current_month()
    return m if valid_month(m) else current_month()


def fnum(name, default=0.0, lo=0.0, hi=1e9):
    try:
        v = float(request.form.get(name, default) or default)
    except ValueError:
        raise ValueError(f"Invalid number for {name}")
    if not (lo <= v <= hi):
        raise ValueError(f"{name} out of range")
    return v


def get_employee_or_404(eid):
    e = db.get_db().execute("SELECT * FROM Employees WHERE id=?", (eid,)).fetchone()
    if not e:
        abort(404)
    return e


def build_payslip(conn, payroll_id):
    p = conn.execute("SELECT * FROM Payroll WHERE id=?", (payroll_id,)).fetchone()
    emp = conn.execute("SELECT * FROM Employees WHERE id=?", (p["employee_id"],)).fetchone()
    no = f"PS-{p['month'].replace('-', '')}-{emp['emp_code']}"
    rel = f"{no}.pdf"
    build_payslip_pdf(os.path.join(PAYSLIP_DIR, rel), no, emp, p)
    conn.execute(
        """INSERT INTO Payslips (payroll_id, payslip_no, pdf_path) VALUES (?,?,?)
           ON CONFLICT(payroll_id) DO UPDATE SET pdf_path=excluded.pdf_path, generated_at=datetime('now')""",
        (payroll_id, no, rel))


def attendance_reviewed(conn, month):
    return conn.execute("SELECT 1 FROM Attendance_Review WHERE month=?", (month,)).fetchone() is not None


def payroll_paid(conn, eid, month):
    return conn.execute("SELECT 1 FROM Payroll WHERE employee_id=? AND month=? AND status='Paid'",
                        (eid, month)).fetchone() is not None


def approved_leave_dates(conn, eid, start, end):
    """Working days between start and end that are covered by an approved leave request."""
    out = set()
    for lv in conn.execute("""SELECT start_date, end_date FROM Leave_Requests WHERE employee_id=? AND status='Approved'
                              AND start_date<=? AND end_date>=?""", (eid, end.isoformat(), start.isoformat())):
        d, e = max(pr.parse_date(lv["start_date"]), start), min(pr.parse_date(lv["end_date"]), end)
        while d <= e:
            if pr.is_working_day(d):
                out.add(d.isoformat())
            d = date.fromordinal(d.toordinal() + 1)
    return out


def pay_blocker(conn, p):
    """Why this payroll record cannot be marked paid yet (None = OK to pay)."""
    if not attendance_reviewed(conn, p["month"]):
        return f"Attendance for {monthname(p['month'])} has not been marked as reviewed."
    if p["net_pay"] < 0:
        return "Net pay is negative - resolve the attendance or salary structure and recalculate first."
    if p["review_flag"] and not p["review_ack_at"]:
        return "Needs HR review: " + (p["review_reason"] or "flagged by the payroll calculation.")
    return None


REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9/_-]{5,39}")


def mark_paid(conn, p, ref, mode):
    cur = conn.execute("UPDATE Payroll SET status='Paid', paid_on=?, payment_ref=?, payment_mode=? "
                       "WHERE id=? AND status!='Paid'", (date.today().isoformat(), ref, mode, p["id"]))
    if cur.rowcount:
        build_payslip(conn, p["id"])
    return cur.rowcount


def can_view_payroll(p):
    return g.user["role"] == "hr" or g.user["employee_id"] == p["employee_id"]


# ---------- auth ----------
@app.route("/")
def index():
    if not g.user:
        return redirect(url_for("login"))
    return redirect(url_for("hr_dashboard" if g.user["role"] == "hr" else "me"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = db.get_db().execute("SELECT * FROM Users WHERE username=? AND active=1",
                                (request.form.get("username", "").strip().lower(),)).fetchone()
        if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
            csrf = secrets.token_hex(16)
            session.clear()
            session["uid"], session["csrf"] = u["id"], csrf
            nxt = request.args.get("next", "")
            if nxt.startswith("/") and not nxt.startswith("//"):
                return redirect(nxt)
            return redirect(url_for("index"))
        flash("Invalid username or password.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        conn = db.get_db()
        if not check_password_hash(g.user["password_hash"], request.form.get("current", "")):
            flash("Current password is incorrect.", "error")
        elif len(request.form.get("new", "")) < 8:
            flash("New password must be at least 8 characters.", "error")
        elif request.form.get("new") != request.form.get("confirm"):
            flash("Passwords do not match.", "error")
        else:
            conn.execute("UPDATE Users SET password_hash=? WHERE id=?",
                         (generate_password_hash(request.form["new"]), g.user["id"]))
            conn.commit()
            flash("Password updated.", "ok")
            return redirect(url_for("index"))
    return render_template("password.html")


# ---------- HR: dashboard & employees ----------
@app.route("/hr")
@hr_required
def hr_dashboard():
    conn = db.get_db()
    month = get_month()
    stats = {
        "employees": conn.execute("SELECT COUNT(*) FROM Employees WHERE status='Active'").fetchone()[0],
        "pending_leaves": conn.execute("SELECT COUNT(*) FROM Leave_Requests WHERE status='Pending'").fetchone()[0],
        "generated": conn.execute("SELECT COUNT(*) FROM Payroll WHERE month=?", (month,)).fetchone()[0],
        "paid": conn.execute("SELECT COUNT(*) FROM Payroll WHERE month=? AND status='Paid'", (month,)).fetchone()[0],
        "net_total": conn.execute("SELECT COALESCE(SUM(net_pay),0) FROM Payroll WHERE month=?", (month,)).fetchone()[0],
    }
    return render_template("hr_dashboard.html", stats=stats, month=month)


@app.route("/hr/employees")
@hr_required
def employees():
    rows = db.get_db().execute(
        """SELECT e.*, (SELECT basic FROM Salary_Structure s WHERE s.employee_id=e.id
                        ORDER BY effective_from DESC, id DESC LIMIT 1) AS basic
           FROM Employees e ORDER BY e.emp_code""").fetchall()
    return render_template("employees.html", rows=rows)


@app.route("/hr/employees/new", methods=["GET", "POST"])
@app.route("/hr/employees/<int:eid>/edit", methods=["GET", "POST"])
@hr_required
def employee_form(eid=None):
    conn = db.get_db()
    emp = get_employee_or_404(eid) if eid else None
    if request.method == "POST":
        f = request.form
        name, doj = f.get("full_name", "").strip(), f.get("date_of_joining", "")
        try:
            pr.parse_date(doj)
            if not name:
                raise ValueError("Name is required")
            leave = int(fnum("annual_paid_leave", 12, 0, 60))
        except ValueError as e:
            flash(f"Invalid input: {e}", "error")
            return render_template("employee_form.html", emp=f if not emp else {**dict(emp), **f.to_dict()}, new=emp is None)
        vals = (name, f.get("email", "").strip(), f.get("phone", "").strip(), f.get("department", "").strip(),
                f.get("designation", "").strip(), doj, f.get("pan", "").strip().upper(),
                f.get("bank_name", "").strip(), f.get("bank_account", "").strip(), leave,
                f.get("status", "Active") if f.get("status") in ("Active", "Inactive") else "Active")
        if emp:
            conn.execute("""UPDATE Employees SET full_name=?, email=?, phone=?, department=?, designation=?,
                            date_of_joining=?, pan=?, bank_name=?, bank_account=?, annual_paid_leave=?, status=?
                            WHERE id=?""", vals + (eid,))
            conn.execute("UPDATE Users SET active=? WHERE employee_id=?", (1 if vals[-1] == "Active" else 0, eid))
            conn.commit()
            flash("Employee updated.", "ok")
            return redirect(url_for("employee_detail", eid=eid))
        code = f.get("emp_code", "").strip().upper()
        if not code:
            n = conn.execute("SELECT COALESCE(MAX(id),0)+1 FROM Employees").fetchone()[0]
            code = f"EMP{n:03d}"
        pw, generated = f.get("password", ""), False
        if not pw:
            pw, generated = secrets.token_urlsafe(9), True
        elif len(pw) < 8:
            flash("Initial password must be at least 8 characters (or leave it blank to auto-generate one).", "error")
            return render_template("employee_form.html", emp=f, new=True)
        if conn.execute("SELECT 1 FROM Employees WHERE emp_code=?", (code,)).fetchone() or \
           conn.execute("SELECT 1 FROM Users WHERE username=?", (code.lower(),)).fetchone():
            flash("Employee code already exists.", "error")
            return render_template("employee_form.html", emp=f, new=True)
        cur = conn.execute("""INSERT INTO Employees (emp_code, full_name, email, phone, department, designation,
                              date_of_joining, pan, bank_name, bank_account, annual_paid_leave, status)
                              VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (code,) + vals)
        conn.execute("INSERT INTO Users (username, password_hash, role, employee_id) VALUES (?,?,'employee',?)",
                     (code.lower(), generate_password_hash(pw), cur.lastrowid))
        conn.commit()
        shown = f"password: {pw} (shown once - the employee should change it after first login)" if generated \
            else "the password you set"
        flash(f"Employee {code} created. Login: {code.lower()} / {shown}. Now add a salary structure.", "ok")
        return redirect(url_for("employee_detail", eid=cur.lastrowid))
    return render_template("employee_form.html", emp=emp, new=emp is None)


@app.route("/hr/employees/<int:eid>")
@hr_required
def employee_detail(eid):
    conn = db.get_db()
    emp = get_employee_or_404(eid)
    structures = conn.execute("SELECT * FROM Salary_Structure WHERE employee_id=? ORDER BY effective_from DESC, id DESC",
                              (eid,)).fetchall()
    history = conn.execute("""SELECT p.*, ps.id AS payslip_id FROM Payroll p LEFT JOIN Payslips ps ON ps.payroll_id=p.id
                              WHERE employee_id=? ORDER BY month DESC""", (eid,)).fetchall()
    return render_template("employee_detail.html", emp=emp, structures=structures, history=history,
                           today=date.today().isoformat())


@app.route("/hr/employees/<int:eid>/structure", methods=["POST"])
@hr_required
def add_structure(eid):
    conn = db.get_db()
    get_employee_or_404(eid)
    try:
        eff = request.form.get("effective_from", "")
        pr.parse_date(eff)
        vals = (eid, eff, fnum("basic", 0, 1), fnum("hra_pct", 40, 0, 100), fnum("da_pct", 10, 0, 100),
                fnum("transport"), fnum("medical"), fnum("other_allowance"), fnum("pf_pct", 12, 0, 100),
                fnum("prof_tax", 200), fnum("tax_pct", 0, 0, 60), request.form.get("note", "").strip(), g.user["id"])
    except ValueError as e:
        flash(f"Invalid input: {e}", "error")
        return redirect(url_for("employee_detail", eid=eid))
    conn.execute("""INSERT INTO Salary_Structure (employee_id, effective_from, basic, hra_pct, da_pct, transport,
                    medical, other_allowance, pf_pct, prof_tax, tax_pct, note, created_by)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", vals)
    conn.commit()
    flash("Salary structure revision saved (applies to months on/after the effective date).", "ok")
    return redirect(url_for("employee_detail", eid=eid))


# ---------- HR: attendance & leave ----------
@app.route("/hr/attendance", methods=["GET", "POST"])
@hr_required
def attendance():
    conn = db.get_db()
    month = get_month()
    emps = conn.execute("SELECT id, emp_code, full_name FROM Employees WHERE status='Active' ORDER BY emp_code").fetchall()
    try:
        eid = int(request.values.get("employee_id") or (emps[0]["id"] if emps else 0))
    except ValueError:
        eid = 0
    emp = conn.execute("SELECT * FROM Employees WHERE id=?", (eid,)).fetchone()
    start, end = pr.month_bounds(month)
    leave_days = approved_leave_dates(conn, eid, start, end) if emp else set()
    if request.method == "POST" and emp:
        if payroll_paid(conn, eid, month):
            flash("Payroll for this month is already paid; its attendance is locked.", "error")
            return redirect(url_for("attendance", employee_id=eid, month=month))
        existing = {r["att_date"]: r["status"] for r in conn.execute(
            "SELECT att_date, status FROM Attendance WHERE employee_id=? AND att_date BETWEEN ? AND ?",
            (eid, start.isoformat(), end.isoformat()))}
        override = request.form.get("override_leave") == "1"
        changed = skipped = overridden = 0
        for d in range(1, end.day + 1):
            dt = date(start.year, start.month, d).isoformat()
            st = request.form.get(f"st_{dt}", "")
            new = st if st in STATUSES and st != "Present" else None  # blank / Present => no exception
            if new == existing.get(dt):
                continue
            if dt in leave_days:
                if not override:  # never silently replace approved leave
                    skipped += 1
                    continue
                overridden += 1
            if new:
                conn.execute("""INSERT INTO Attendance (employee_id, att_date, status) VALUES (?,?,?)
                                ON CONFLICT(employee_id, att_date) DO UPDATE SET status=excluded.status""",
                             (eid, dt, new))
            else:
                conn.execute("DELETE FROM Attendance WHERE employee_id=? AND att_date=?", (eid, dt))
            changed += 1
        if changed:  # the register changed, so the month has to be reviewed again
            conn.execute("DELETE FROM Attendance_Review WHERE month=?", (month,))
        conn.commit()
        flash("Attendance saved." if changed or not skipped else "No attendance changes were saved.", "ok")
        if skipped:
            flash(f"{skipped} day(s) belong to approved leave and were NOT changed. Tick "
                  "'Override approved leave' if you really want to change them.", "error")
        if overridden:
            flash(f"{overridden} day(s) of approved leave were overridden.", "ok")
        if changed:
            flash(f"Attendance review for {monthname(month)} was reset - mark it reviewed again before paying.", "ok")
        return redirect(url_for("attendance", employee_id=eid, month=month))
    marked = {}
    if emp:
        marked = {r["att_date"]: r["status"] for r in conn.execute(
            "SELECT att_date, status FROM Attendance WHERE employee_id=? AND att_date BETWEEN ? AND ?",
            (eid, start.isoformat(), end.isoformat()))}
    days = [{"date": date(start.year, start.month, d), "status": marked.get(date(start.year, start.month, d).isoformat(), ""),
             "off": not pr.is_working_day(date(start.year, start.month, d)),
             "leave": date(start.year, start.month, d).isoformat() in leave_days} for d in range(1, end.day + 1)]
    return render_template("attendance.html", emps=emps, emp=emp, month=month, days=days,
                           reviewed=attendance_reviewed(conn, month),
                           locked=bool(emp) and payroll_paid(conn, eid, month))


@app.route("/hr/attendance/review", methods=["POST"])
@hr_required
def attendance_review():
    conn = db.get_db()
    month = get_month()
    _, end = pr.month_bounds(month)
    if end >= date.today():
        flash("The month has not ended yet - attendance can only be reviewed once the month is over.", "error")
    else:
        conn.execute("INSERT OR IGNORE INTO Attendance_Review (month, reviewed_by) VALUES (?,?)", (month, g.user["id"]))
        conn.commit()
        flash(f"Attendance for {monthname(month)} marked as reviewed.", "ok")
    return redirect(url_for("payroll_list", month=month))


@app.route("/hr/leaves")
@hr_required
def leaves_hr():
    rows = db.get_db().execute("""SELECT l.*, e.emp_code, e.full_name FROM Leave_Requests l
                                  JOIN Employees e ON e.id=l.employee_id
                                  ORDER BY (l.status='Pending') DESC, l.created_at DESC""").fetchall()
    return render_template("leaves_hr.html", rows=rows)


def paid_leave_used(conn, eid, year, exclude=None):
    """Paid-leave days actually taken in a calendar year (from the attendance register).
    exclude=(start, end) ignores a date range, used while (re)deciding a leave request."""
    sql = "SELECT COUNT(*) FROM Attendance WHERE employee_id=? AND status='Paid Leave' AND substr(att_date,1,4)=?"
    args = [eid, str(year)]
    if exclude:
        sql += " AND att_date NOT BETWEEN ? AND ?"
        args += list(exclude)
    return conn.execute(sql, args).fetchone()[0]


@app.route("/hr/leaves/<int:lid>/<action>", methods=["POST"])
@hr_required
def leave_decide(lid, action):
    conn = db.get_db()
    lv = conn.execute("SELECT * FROM Leave_Requests WHERE id=?", (lid,)).fetchone()
    if not lv or lv["status"] != "Pending" or action not in ("approve", "reject"):
        abort(400)
    if action == "reject":
        conn.execute("UPDATE Leave_Requests SET status='Rejected', decided_by=?, decided_at=datetime('now') WHERE id=?",
                     (g.user["id"], lid))
    else:
        emp = conn.execute("SELECT * FROM Employees WHERE id=?", (lv["employee_id"],)).fetchone()
        d, end = pr.parse_date(lv["start_date"]), pr.parse_date(lv["end_date"])
        span_months, x = [], d
        while x <= end:
            m = f"{x.year}-{x.month:02d}"
            if m not in span_months:
                span_months.append(m)
            x = date.fromordinal(x.toordinal() + 1)
        for m in span_months:
            if payroll_paid(conn, emp["id"], m):
                flash(f"Payroll for {monthname(m)} is already paid, so this leave cannot be approved.", "error")
                return redirect(url_for("leaves_hr"))
        # Each working day draws on the paid-leave balance of ITS OWN calendar year (Dec/Jan leave is split).
        balance, per_year, paid, total = {}, {}, 0, 0
        months = set()
        while d <= end:
            if pr.is_working_day(d):
                if d.year not in balance:
                    balance[d.year] = max(0, emp["annual_paid_leave"] - paid_leave_used(
                        conn, emp["id"], d.year, exclude=(lv["start_date"], lv["end_date"])))
                if lv["leave_type"] == "Paid" and balance[d.year] > 0:
                    st = "Paid Leave"
                    balance[d.year] -= 1
                    paid += 1
                    per_year[d.year] = per_year.get(d.year, 0) + 1
                else:
                    st = "Unpaid Leave"
                total += 1
                months.add(f"{d.year}-{d.month:02d}")
                conn.execute("""INSERT INTO Attendance (employee_id, att_date, status) VALUES (?,?,?)
                                ON CONFLICT(employee_id, att_date) DO UPDATE SET status=excluded.status""",
                             (emp["id"], d.isoformat(), st))
            d = date.fromordinal(d.toordinal() + 1)
        conn.executemany("DELETE FROM Attendance_Review WHERE month=?", [(m,) for m in months])
        conn.execute("""UPDATE Leave_Requests SET status='Approved', paid_days=?, decided_by=?, decided_at=datetime('now')
                        WHERE id=?""", (paid, g.user["id"], lid))
        if lv["leave_type"] == "Paid" and (paid < total or len(per_year) > 1):
            split = ", ".join(f"{y}: {n}" for y, n in sorted(per_year.items())) or "none"
            flash(f"Approved: {paid} paid day(s) (by calendar year - {split}); {total - paid} converted to unpaid "
                  "where that year's balance ran out.", "ok")
    conn.commit()
    flash(f"Leave request {action}d.", "ok")
    return redirect(url_for("leaves_hr"))


# ---------- HR: payroll ----------
@app.route("/hr/payroll")
@hr_required
def payroll_list():
    month = get_month()
    rows = db.get_db().execute(
        """SELECT p.*, e.emp_code, e.full_name, ps.id AS payslip_id FROM Payroll p
           JOIN Employees e ON e.id=p.employee_id LEFT JOIN Payslips ps ON ps.payroll_id=p.id
           WHERE p.month=? ORDER BY e.emp_code""", (month,)).fetchall()
    conn = db.get_db()
    tot = lambda k: float(sum((pr.D(r[k]) for r in rows), Decimal(0)))  # Decimal sum: no float drift
    totals = {"gross": tot("gross"), "ded": tot("total_deductions"), "net": tot("net_pay")}
    blockers = {r["id"]: pay_blocker(conn, r) for r in rows if r["status"] != "Paid"}
    _, mend = pr.month_bounds(month)
    review = conn.execute("""SELECT r.*, u.username FROM Attendance_Review r LEFT JOIN Users u ON u.id=r.reviewed_by
                             WHERE r.month=?""", (month,)).fetchone()
    return render_template("payroll.html", rows=rows, month=month, totals=totals, blockers=blockers,
                           att_review=review, month_over=mend < date.today())


@app.route("/hr/payroll/run", methods=["POST"])
@hr_required
def payroll_run():
    conn = db.get_db()
    month = get_month()
    if month > current_month():
        flash("Cannot run payroll for a future month.", "error")
        return redirect(url_for("payroll_list", month=month))
    counts = {"ok": 0, "paid": 0, "no_structure": [], "not_joined": 0}
    for emp in conn.execute("SELECT * FROM Employees WHERE status='Active'").fetchall():
        res, pid = pr.run_for_employee(conn, emp, month)
        if res == "ok":
            build_payslip(conn, pid)
            counts["ok"] += 1
        elif res == "no_structure":
            counts["no_structure"].append(emp["emp_code"])
        else:
            counts[res] += 1
    conn.commit()
    flagged = conn.execute("SELECT COUNT(*) FROM Payroll WHERE month=? AND status!='Paid' AND review_flag=1",
                           (month,)).fetchone()[0]
    if flagged:
        flash(f"{flagged} payroll record(s) are flagged for HR review (zero or negative pay) and cannot be paid "
              "until reviewed.", "error")
    msg = f"Payroll for {monthname(month)}: {counts['ok']} calculated"
    if counts["paid"]:
        msg += f", {counts['paid']} already paid (unchanged)"
    flash(msg + ".", "ok")
    if counts["no_structure"]:
        flash("No salary structure for: " + ", ".join(counts["no_structure"]), "error")
    return redirect(url_for("payroll_list", month=month))


def _wants_simulated():
    return DEMO_MODE and request.form.get("simulate") == "1"


@app.route("/hr/payroll/<int:pid>/ack-review", methods=["POST"])
@hr_required
def payroll_ack_review(pid):
    conn = db.get_db()
    p = conn.execute("SELECT * FROM Payroll WHERE id=?", (pid,)).fetchone()
    if not p:
        abort(404)
    if p["status"] == "Paid" or not p["review_flag"]:
        pass
    elif p["net_pay"] < 0:
        flash("Negative net pay cannot be approved - fix the attendance or salary structure and recalculate.", "error")
    else:
        conn.execute("UPDATE Payroll SET review_ack_by=?, review_ack_at=datetime('now') WHERE id=?", (g.user["id"], pid))
        conn.commit()
        flash("Review recorded.", "ok")
    return redirect(url_for("payroll_list", month=p["month"]))


@app.route("/hr/payroll/<int:pid>/pay", methods=["POST"])
@hr_required
def payroll_pay(pid):
    conn = db.get_db()
    p = conn.execute("SELECT * FROM Payroll WHERE id=?", (pid,)).fetchone()
    if not p:
        abort(404)
    if p["status"] == "Paid":
        return redirect(url_for("payroll_list", month=p["month"]))
    reason = pay_blocker(conn, p)
    if reason:
        flash(reason, "error")
    elif p["net_pay"] == 0:  # nothing to transfer: close the record without a bank reference
        mark_paid(conn, p, "NIL - no payment due", "Actual")
        conn.commit()
        flash("Zero-pay record closed (no payment due).", "ok")
    elif _wants_simulated():
        mark_paid(conn, p, "SIMULATED-" + secrets.token_hex(4).upper(), "Simulated")
        conn.commit()
        flash("Recorded as a SIMULATED payment (demo only - no money moved).", "ok")
    else:
        ref = request.form.get("payment_ref", "").strip()
        if not REF_RE.fullmatch(ref):
            flash("Enter the real bank/UTR payment reference (6-40 letters, digits, - _ /) to record an actual payment.",
                  "error")
        else:
            mark_paid(conn, p, ref, "Actual")
            conn.commit()
            flash("Payment recorded.", "ok")
    return redirect(url_for("payroll_list", month=p["month"]))


@app.route("/hr/payroll/pay-all", methods=["POST"])
@hr_required
def payroll_pay_all():
    conn = db.get_db()
    month = get_month()
    simulated = _wants_simulated()
    batch = request.form.get("batch_ref", "").strip()
    if not simulated and not REF_RE.fullmatch(batch):
        flash("Enter the bank batch/UTR reference for this payment run (6-40 letters, digits, - _ /).", "error")
        return redirect(url_for("payroll_list", month=month))
    done, skipped = 0, []
    for p in conn.execute("SELECT * FROM Payroll WHERE month=? AND status!='Paid'", (month,)).fetchall():
        reason = pay_blocker(conn, p)
        if reason:
            skipped.append(p["employee_id"])
            continue
        if p["net_pay"] == 0:
            ref, mode = "NIL - no payment due", "Actual"
        elif simulated:
            ref, mode = "SIMULATED-" + secrets.token_hex(4).upper(), "Simulated"
        else:
            ref, mode = batch, "Actual"
        done += mark_paid(conn, p, ref, mode)
    conn.commit()
    flash(f"{done} payroll record(s) marked as paid" + (" (SIMULATED)." if simulated else "."), "ok")
    if skipped:
        flash(f"{len(skipped)} record(s) were not paid because they are blocked (attendance not reviewed, "
              "or flagged for HR review). See the Payroll table.", "error")
    return redirect(url_for("payroll_list", month=month))


# ---------- Employee self-service ----------
@app.route("/me")
@employee_required
def me():
    conn = db.get_db()
    emp = get_employee_or_404(g.user["employee_id"])
    structure = pr.structure_for_month(conn, emp["id"], current_month())
    used = paid_leave_used(conn, emp["id"], date.today().year)
    latest = conn.execute("SELECT * FROM Payroll WHERE employee_id=? ORDER BY month DESC LIMIT 1", (emp["id"],)).fetchone()
    return render_template("me.html", emp=emp, s=structure, leave_left=emp["annual_paid_leave"] - used, latest=latest)


@app.route("/me/payslips")
@employee_required
def my_payslips():
    rows = db.get_db().execute("""SELECT p.*, ps.id AS payslip_id FROM Payroll p LEFT JOIN Payslips ps ON ps.payroll_id=p.id
                                  WHERE p.employee_id=? ORDER BY p.month DESC""", (g.user["employee_id"],)).fetchall()
    structures = db.get_db().execute("SELECT * FROM Salary_Structure WHERE employee_id=? ORDER BY effective_from DESC",
                                     (g.user["employee_id"],)).fetchall()
    return render_template("my_payslips.html", rows=rows, structures=structures)


@app.route("/me/attendance")
@employee_required
def my_attendance():
    month = get_month()
    start, end = pr.month_bounds(month)
    marked = {r["att_date"]: r["status"] for r in db.get_db().execute(
        "SELECT att_date, status FROM Attendance WHERE employee_id=? AND att_date BETWEEN ? AND ?",
        (g.user["employee_id"], start.isoformat(), end.isoformat()))}
    days = []
    for d in range(1, end.day + 1):
        dt = date(start.year, start.month, d)
        off = not pr.is_working_day(dt)
        days.append({"date": dt, "off": off, "status": "Weekly Off" if off else marked.get(dt.isoformat(), "Present")})
    return render_template("my_attendance.html", days=days, month=month)


@app.route("/me/leaves", methods=["GET", "POST"])
@employee_required
def my_leaves():
    conn = db.get_db()
    eid = g.user["employee_id"]
    if request.method == "POST":
        try:
            s, e = pr.parse_date(request.form["start_date"]), pr.parse_date(request.form["end_date"])
            ltype = request.form.get("leave_type")
            if e < s or ltype not in ("Paid", "Unpaid"):
                raise ValueError
            days = pr.working_days_between(s, e)
            if days == 0:
                flash("Selected range has no working days.", "error")
            elif conn.execute("""SELECT 1 FROM Leave_Requests WHERE employee_id=? AND status!='Rejected'
                                 AND start_date<=? AND end_date>=?""", (eid, e.isoformat(), s.isoformat())).fetchone():
                flash("You already have a leave request overlapping these dates.", "error")
            else:
                conn.execute("""INSERT INTO Leave_Requests (employee_id, start_date, end_date, leave_type, reason, days)
                                VALUES (?,?,?,?,?,?)""", (eid, s.isoformat(), e.isoformat(), ltype,
                                                          request.form.get("reason", "").strip()[:300], days))
                conn.commit()
                flash("Leave request submitted.", "ok")
        except (ValueError, KeyError):
            flash("Please enter a valid date range and leave type.", "error")
        return redirect(url_for("my_leaves"))
    rows = conn.execute("SELECT * FROM Leave_Requests WHERE employee_id=? ORDER BY created_at DESC", (eid,)).fetchall()
    emp = get_employee_or_404(eid)
    left = emp["annual_paid_leave"] - paid_leave_used(conn, eid, date.today().year)
    return render_template("my_leaves.html", rows=rows, left=left, total=emp["annual_paid_leave"])


# ---------- payslips (shared) ----------
@app.route("/payslip/<int:pid>")
@login_required
def payslip_view(pid):
    conn = db.get_db()
    p = conn.execute("SELECT * FROM Payroll WHERE id=?", (pid,)).fetchone()
    if not p:
        abort(404)
    if not can_view_payroll(p):
        abort(403)
    emp = conn.execute("SELECT * FROM Employees WHERE id=?", (p["employee_id"],)).fetchone()
    s = conn.execute("SELECT * FROM Salary_Structure WHERE id=?", (p["structure_id"],)).fetchone()
    ps = conn.execute("SELECT * FROM Payslips WHERE payroll_id=?", (pid,)).fetchone()
    explanation = ex.explain(p, s) if request.args.get("explain") else None
    return render_template("payslip.html", p=p, emp=emp, s=s, ps=ps, explanation=explanation,
                           ai_enabled=bool(os.environ.get("ANTHROPIC_API_KEY")))


@app.route("/payslip/<int:pid>/pdf")
@login_required
def payslip_pdf(pid):
    conn = db.get_db()
    p = conn.execute("SELECT * FROM Payroll WHERE id=?", (pid,)).fetchone()
    if not p:
        abort(404)
    if not can_view_payroll(p):
        abort(403)
    ps = conn.execute("SELECT * FROM Payslips WHERE payroll_id=?", (pid,)).fetchone()
    path = os.path.join(PAYSLIP_DIR, ps["pdf_path"]) if ps else None
    if not path or not os.path.exists(path):
        build_payslip(conn, pid)
        conn.commit()
        ps = conn.execute("SELECT * FROM Payslips WHERE payroll_id=?", (pid,)).fetchone()
        path = os.path.join(PAYSLIP_DIR, ps["pdf_path"])
    return send_file(path, mimetype="application/pdf", as_attachment=request.args.get("dl") == "1",
                     download_name=f"{ps['payslip_no']}.pdf")


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=int(os.environ.get("PORT", 5000)))
