"""Run with:  python -m unittest discover -s tests -v   (from the project folder)."""
import importlib
import os
import sys
import tempfile
import unittest
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import payroll as pr  # noqa: E402

EMP = {"date_of_joining": "2020-01-01"}
S1 = {"id": 1, "effective_from": "2020-01-01", "basic": 10000, "hra_pct": 40, "da_pct": 10, "transport": 1600,
      "medical": 1250, "other_allowance": 0, "pf_pct": 12, "prof_tax": 200, "tax_pct": 0}
MONTH = "2025-11"  # a past month, so the tests do not depend on today's date


def D(x):
    return Decimal(str(x))


class CalcTests(unittest.TestCase):
    def test_zero_payable_days_is_not_negative(self):
        att = [(d.isoformat(), "Absent") for d in pr.working_dates(MONTH)]
        r = pr.compute_payroll(EMP, S1, att, MONTH)
        self.assertEqual(r["payable_days"], 0)
        self.assertEqual(r["net_pay"], 0)  # was -1400 before the fix
        self.assertEqual((r["pf"], r["prof_tax"], r["income_tax"]), (0, 0, 0))
        self.assertEqual(r["review_flag"], 1)

    def test_totals_reconcile_to_the_paisa(self):
        s = dict(S1, basic=33333.33, hra_pct=37.5, da_pct=7.25, tax_pct=10, medical=1234.57)
        att = [("2025-11-04", "Absent"), ("2025-11-12", "Half Day"), ("2025-11-13", "Unpaid Leave")]
        r = pr.compute_payroll(EMP, s, att, MONTH)
        gross = sum(D(r[k]) for k in ("basic", "hra", "da", "transport", "medical", "other_allowance"))
        ded = sum(D(r[k]) for k in ("pf", "prof_tax", "income_tax", "lop_deduction"))
        self.assertEqual(gross, D(r["gross"]))
        self.assertEqual(ded, D(r["total_deductions"]))
        self.assertEqual(gross - ded, D(r["net_pay"]))

    def test_negative_net_is_flagged(self):
        s = dict(S1, prof_tax=5000)
        att = [(d.isoformat(), "Absent") for d in pr.working_dates(MONTH)[:-1]]  # 1 payable day
        r = pr.compute_payroll(EMP, s, att, MONTH)
        self.assertLess(r["net_pay"], 0)
        self.assertEqual(r["review_flag"], 1)

    def test_mid_month_raise_is_prorated(self):
        s2 = dict(S1, id=2, effective_from="2025-11-15", basic=20000)
        r = pr.compute_payroll(EMP, [S1, s2], [], MONTH)
        wd = len(pr.working_dates(MONTH))
        old = sum(1 for d in pr.working_dates(MONTH) if d.isoformat() < "2025-11-15")
        expected = (D(10000) * old + D(20000) * (wd - old)) / wd
        self.assertEqual(D(r["basic"]), expected.quantize(Decimal("0.01")))
        self.assertIsNotNone(r["proration_note"])
        self.assertEqual(r["structure_id"], 2)

    def test_no_proration_when_revision_starts_on_first_day(self):
        s2 = dict(S1, id=2, effective_from="2025-11-01", basic=20000)
        r = pr.compute_payroll(EMP, [S1, s2], [], MONTH)
        self.assertEqual(r["basic"], 20000)
        self.assertIsNone(r["proration_note"])


class AppTests(unittest.TestCase):
    PW = "Demo-pass-123"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ.update(SECRET_KEY="t" * 40, PAYROLL_DB=os.path.join(cls.tmp.name, "t.db"),
                          SEED_DEMO_DATA="1", DEMO_PASSWORD=cls.PW)
        os.environ.pop("DEMO_MODE", None)
        for m in ("db", "app"):
            sys.modules.pop(m, None)
        cls.app_mod = importlib.import_module("app")
        cls.db = sys.modules["db"]
        cls.app_mod.PAYSLIP_DIR = os.path.join(cls.tmp.name, "payslips")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.c = self.app_mod.app.test_client()
        self.c.get("/login")
        self.login("admin")

    def csrf(self):
        with self.c.session_transaction() as s:
            return s["csrf"]

    def login(self, user):
        self.c.post("/login", data={"username": user, "password": self.PW, "csrf_token": self.csrf()})

    def post(self, url, **data):
        return self.c.post(url, data=dict(data, csrf_token=self.csrf()), follow_redirects=True)

    def q(self, sql, *a):
        conn = self.db.connect()
        try:
            return conn.execute(sql, a).fetchall()
        finally:
            conn.close()

    def x(self, sql, *a):
        conn = self.db.connect()
        conn.execute(sql, a)
        conn.commit()
        conn.close()

    def test_01_secret_key_is_generated_per_install(self):
        kf = os.path.join(self.tmp.name, "key")
        saved = os.environ.pop("SECRET_KEY")
        os.environ["SECRET_KEY_FILE"] = kf
        try:
            sys.modules.pop("app", None)
            m = importlib.import_module("app")
            key = open(kf).read().strip()
            self.assertGreaterEqual(len(key), 32)
            self.assertEqual(m.app.config["SECRET_KEY"], key)
        finally:
            os.environ["SECRET_KEY"] = saved
            os.environ.pop("SECRET_KEY_FILE")
            sys.modules["app"] = self.app_mod

    def test_02_payment_flow(self):
        self.post("/hr/payroll/run", month=MONTH)
        pid = self.q("SELECT id FROM Payroll WHERE month=? AND employee_id=1", MONTH)[0]["id"]
        # blocked until attendance is reviewed
        self.post(f"/hr/payroll/{pid}/pay", payment_ref="UTR123456789")
        self.assertEqual(self.q("SELECT status FROM Payroll WHERE id=?", pid)[0]["status"], "Generated")
        self.post("/hr/attendance/review", month=MONTH)
        # no reference -> rejected; demo mode is off so no auto reference either
        self.post(f"/hr/payroll/{pid}/pay", payment_ref="")
        self.assertEqual(self.q("SELECT status FROM Payroll WHERE id=?", pid)[0]["status"], "Generated")
        self.post(f"/hr/payroll/{pid}/pay", payment_ref="UTR123456789")
        row = self.q("SELECT * FROM Payroll WHERE id=?", pid)[0]
        self.assertEqual((row["status"], row["payment_ref"], row["payment_mode"]), ("Paid", "UTR123456789", "Actual"))
        # re-running payroll leaves paid records untouched
        before = tuple(row)
        self.x("UPDATE Attendance SET status='Absent' WHERE 0")  # no-op, keeps the helper exercised
        self.post("/hr/payroll/run", month=MONTH)
        self.assertEqual(tuple(self.q("SELECT * FROM Payroll WHERE id=?", pid)[0]), before)
        # attendance for a paid month is locked
        self.post("/hr/attendance?employee_id=1&month=" + MONTH, employee_id=1, month=MONTH, **{"st_2025-11-03": "Absent"})
        self.assertEqual(self.q("SELECT COUNT(*) c FROM Attendance WHERE employee_id=1 AND att_date='2025-11-03'")[0]["c"], 0)

    def test_03_zero_pay_needs_review_and_is_not_negative(self):
        month = "2025-10"
        for d in pr.working_dates(month):
            self.x("INSERT OR REPLACE INTO Attendance (employee_id, att_date, status) VALUES (3,?, 'Absent')", d.isoformat())
        self.post("/hr/payroll/run", month=month)
        p = self.q("SELECT * FROM Payroll WHERE month=? AND employee_id=3", month)[0]
        self.assertEqual(p["net_pay"], 0)
        self.assertEqual(p["review_flag"], 1)
        self.post("/hr/attendance/review", month=month)
        self.post(f"/hr/payroll/{p['id']}/pay")
        self.assertEqual(self.q("SELECT status FROM Payroll WHERE id=?", p["id"])[0]["status"], "Generated")  # needs review
        self.post(f"/hr/payroll/{p['id']}/ack-review")
        self.post(f"/hr/payroll/{p['id']}/pay")
        self.assertEqual(self.q("SELECT status FROM Payroll WHERE id=?", p["id"])[0]["status"], "Paid")

    def test_04_attendance_edit_cannot_replace_approved_leave(self):
        month = "2025-09"
        self.x("INSERT INTO Leave_Requests (employee_id,start_date,end_date,leave_type,days,paid_days,status) "
               "VALUES (4,'2025-09-10','2025-09-10','Paid',1,1,'Approved')")
        self.x("INSERT INTO Attendance (employee_id,att_date,status) VALUES (4,'2025-09-10','Paid Leave')")
        self.post("/hr/attendance?employee_id=4&month=" + month, employee_id=4, month=month,
                  **{"st_2025-09-10": "Absent", "st_2025-09-11": "Absent"})
        st = {r["att_date"]: r["status"] for r in self.q("SELECT * FROM Attendance WHERE employee_id=4 AND att_date LIKE '2025-09%'")}
        self.assertEqual(st["2025-09-10"], "Paid Leave")  # protected
        self.assertEqual(st["2025-09-11"], "Absent")  # normal edit still works
        self.post("/hr/attendance?employee_id=4&month=" + month, employee_id=4, month=month, override_leave="1",
                  **{"st_2025-09-10": "Absent", "st_2025-09-11": "Absent"})
        self.assertEqual(self.q("SELECT status FROM Attendance WHERE employee_id=4 AND att_date='2025-09-10'")[0]["status"], "Absent")

    def test_05_leave_across_new_year_uses_each_years_balance(self):
        for d in list(pr.working_dates("2026-03"))[:10]:  # 10 paid days already used in 2026
            self.x("INSERT OR REPLACE INTO Attendance (employee_id,att_date,status) VALUES (2,?, 'Paid Leave')", d.isoformat())
        self.x("INSERT INTO Leave_Requests (employee_id,start_date,end_date,leave_type,days) "
               "VALUES (2,'2026-12-28','2027-01-05','Paid',8)")
        lid = self.q("SELECT id FROM Leave_Requests WHERE employee_id=2 ORDER BY id DESC LIMIT 1")[0]["id"]
        self.post(f"/hr/leaves/{lid}/approve")
        st = {r["att_date"]: r["status"] for r in self.q(
            "SELECT * FROM Attendance WHERE employee_id=2 AND att_date>='2026-12-28'")}
        dec = [v for k, v in st.items() if k.startswith("2026")]
        jan = [v for k, v in st.items() if k.startswith("2027")]
        self.assertEqual(sorted(dec), ["Paid Leave", "Paid Leave", "Unpaid Leave", "Unpaid Leave"])  # 2 left in 2026
        self.assertEqual(jan, ["Paid Leave"] * 4)  # full 2027 balance available

    def test_06_new_employee_gets_no_shared_password(self):
        r = self.post("/hr/employees/new", full_name="Test User", date_of_joining="2025-01-01", annual_paid_leave="12")
        self.assertNotIn(b"Welcome@123", r.data)
        h = self.q("SELECT password_hash FROM Users WHERE username='emp005'")[0]["password_hash"]
        from werkzeug.security import check_password_hash
        self.assertFalse(check_password_hash(h, "Welcome@123"))

    def test_07_pdf_masks_bank_and_pan(self):
        import pdf
        self.assertEqual(pdf.mask_tail("123456789012"), "XXXXXXXX9012")
        self.assertEqual(pdf.mask_pan("ABCDE1234F"), "XXXXXX234F")
        self.assertEqual(pdf.mask_tail(""), "-")


if __name__ == "__main__":
    unittest.main()
