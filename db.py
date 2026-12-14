import os
import secrets
import sqlite3
from flask import g
from werkzeug.security import generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("PAYROLL_DB", os.path.join(BASE_DIR, "payroll.db"))

# Columns added after the first release; applied to older databases on startup.
_MIGRATIONS = {
    "Payroll": [
        ("payment_mode", "TEXT CHECK (payment_mode IN ('Actual','Simulated'))"),
        ("review_flag", "INTEGER NOT NULL DEFAULT 0"),
        ("review_reason", "TEXT"),
        ("review_ack_by", "INTEGER"),
        ("review_ack_at", "TEXT"),
        ("proration_note", "TEXT"),
    ],
}


def get_db():
    if "db" not in g:
        g.db = connect()
    return g.db


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def _migrate(conn):
    for table, cols in _MIGRATIONS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db(seed=False):
    """Create tables. Demo data is only added when seed=True (opt-in)."""
    conn = connect()
    with open(os.path.join(BASE_DIR, "schema.sql"), encoding="utf-8") as f:
        conn.executescript(f.read())
    _migrate(conn)
    has_users = conn.execute("SELECT COUNT(*) FROM Users").fetchone()[0]
    if seed and not has_users:
        seed_data(conn)
    conn.commit()
    conn.close()


def create_hr_user(username, password):
    """Create an HR login (used for real deployments instead of demo seeding)."""
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    conn = connect()
    conn.execute("INSERT INTO Users (username, password_hash, role) VALUES (?,?,'hr')",
                 (username.strip().lower(), generate_password_hash(password)))
    conn.commit()
    conn.close()


def seed_data(conn):
    """Synthetic demo data: 1 HR user, 4 fictional employees, some November 2026 attendance.

    Passwords come from DEMO_PASSWORD; if it is not set a random one is generated and printed once.
    No password is hard-coded in the source.
    """
    pw = os.environ.get("DEMO_PASSWORD")
    if not pw:
        pw = secrets.token_urlsafe(9)
        print(f"[demo seed] No DEMO_PASSWORD set. Generated password for ALL demo users: {pw}")
    elif len(pw) < 8:
        raise ValueError("DEMO_PASSWORD must be at least 8 characters.")
    pw_hash = generate_password_hash(pw)
    conn.execute("INSERT INTO Users (username, password_hash, role) VALUES (?,?,'hr')", ("admin", pw_hash))
    employees = [
        ("EMP001", "Ananya Rao", "ananya@example.com", "Engineering", "Software Engineer", "2023-06-01", 45000, 1250, 5000, 5),
        ("EMP002", "Rahul Verma", "rahul@example.com", "Finance", "Accountant", "2022-01-10", 38000, 1250, 2000, 0),
        ("EMP003", "Meera Nair", "meera@example.com", "Human Resources", "HR Executive", "2024-02-15", 32000, 1250, 1000, 0),
        ("EMP004", "Kiran Patel", "kiran@example.com", "Sales", "Sales Manager", "2021-09-20", 60000, 1250, 8000, 10),
    ]
    for code, name, email, dept, desig, doj, basic, medical, other, tax in employees:
        cur = conn.execute(
            """INSERT INTO Employees (emp_code, full_name, email, department, designation,
               date_of_joining, bank_name, bank_account) VALUES (?,?,?,?,?,?,?,?)""",
            (code, name, email, dept, desig, doj, "Demo Bank", "0000000000" + code[-4:]),
        )
        eid = cur.lastrowid
        conn.execute(
            "INSERT INTO Users (username, password_hash, role, employee_id) VALUES (?,?,'employee',?)",
            (code.lower(), pw_hash, eid),
        )
        conn.execute(
            """INSERT INTO Salary_Structure (employee_id, effective_from, basic, hra_pct, da_pct,
               transport, medical, other_allowance, pf_pct, prof_tax, tax_pct, note)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (eid, doj, basic, 40, 10, 1600, medical, other, 12, 200, tax, "Initial structure"),
        )
    # Demo attendance for November 2026 (exceptions only; unmarked = present)
    conn.executemany(
        "INSERT INTO Attendance (employee_id, att_date, status) VALUES (?,?,?)",
        [
            (1, "2026-11-04", "Absent"),
            (1, "2026-11-12", "Half Day"),
            (1, "2026-11-18", "Paid Leave"),
            (2, "2026-11-09", "Unpaid Leave"),
            (4, "2026-11-23", "Paid Leave"),
        ],
    )
