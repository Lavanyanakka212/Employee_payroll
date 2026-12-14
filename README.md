# PayrollPro – Employee Payroll & Salary Management System

Flask + SQLite web app with HR and Employee logins, versioned salary structures, attendance & leave,
automatic monthly payroll, PDF payslips, payment status, salary history, and an optional
GenAI "explain my salary" feature grounded in approved policies.

## Quick start (fresh clone)
Everything lives in this one folder. Python 3.10+.
```bash
python -m venv venv && source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python run_demo.py                                     # http://127.0.0.1:5000
```
Sign in with **admin / Demo@12345** (HR) or **emp001 / Demo@12345** (employee). This local demo shortcut seeds synthetic data
and uses simulated payments. For a hosted deployment do not use it: set your own `DEMO_PASSWORD`, or create an HR login with
`python init_db.py --create-hr <username>`, and start with `python app.py`.

If you ran an older version, delete the old `payroll.db` first.

* **Demo data is opt-in.** With `SEED_DEMO_DATA=1` the first start creates synthetic data: HR user `admin` and employees
  `emp001`…`emp004`, all with `DEMO_PASSWORD`. Nothing is seeded otherwise.
* **Real use:** start without `SEED_DEMO_DATA` and create an HR login: `python init_db.py --create-hr <username>`.
* `SECRET_KEY`: set your own (≥ 32 chars) in production. If unset, a unique random key is generated once and stored in the git-ignored `.secret_key` file - no shared default key exists.
* Demo payments: set `DEMO_MODE=1` to allow clearly labelled **simulated** payments without a bank reference. Without it,
  every payment needs a real reference.
* Run the tests: `python -m unittest discover -s tests -v`

Demo attendance exists for **November 2026**: HR → Payroll → pick 2026-11 → *Run payroll* → *Attendance reviewed* → pay.

## Features → where
| Feature | Location |
|---|---|
| Employee & HR login (role-based, CSRF-protected, hashed passwords) | `app.py` auth routes |
| Salary structures (versioned by effective date = salary history) | `Salary_Structure`, Employee page |
| Attendance & leave (apply / approve / auto-mark / balance) | `/hr/attendance`, `/hr/leaves`, `/me/leaves` |
| Allowances & deductions | HRA, DA, transport, medical, other; PF, prof. tax, income tax, LOP |
| Monthly calculation | `payroll.py` (pure functions, easy to unit-test) |
| PDF payslips | `pdf.py` (ReportLab) |
| Payment status | Generated → Paid (single or bulk), with real txn reference (or labelled simulated in demo mode) |
| Salary history | Employee page (HR) and *Payslips* page (employee) |

## Database tables
`Users, Employees, Attendance, Salary_Structure, Payroll, Payslips` (+ `Leave_Requests`). See `schema.sql`.

## Calculation rules (`policies.json` is the single source of truth)
* Money is calculated with `Decimal`, each amount is rounded to the paisa *before* totalling, so payslips reconcile exactly.
* Working days = Mon–Sat; unmarked days = Present (HR records only exceptions).
* LOP days = Absent + Unpaid Leave + 0.5 × Half Day + days before joining.
* Gross = Basic + HRA(% basic) + DA(% basic) + Transport + Medical + Other.
* LOP deduction = Gross ÷ working days × LOP days. PF = PF% × Basic. Income tax estimate = Tax% × (Gross − LOP deduction − PF).
* Net = Gross − (PF + Professional tax + Income tax + LOP deduction).
* **Zero payable days:** no salary is payable, PF / professional tax / income tax are waived (net = 0). The record is flagged and
  HR must confirm it before it can be closed. **Negative net pay** is flagged and can never be paid.
* **Mid-month salary revision:** prorated by working days - each day is paid at the structure in force that day.
* **Attendance review:** HR must click *Attendance reviewed* for a (finished) month before anything can be marked paid. Editing
  attendance or approving leave afterwards resets it. Approved leave days are protected from manual attendance edits unless
  *Override approved leave* is ticked. Attendance of a month whose payroll is paid is locked.
* **Leave across 31 Dec:** each day uses the paid-leave balance of its own calendar year.
* **Payments:** *Mark paid* needs a real bank/UTR reference (or is recorded as `Simulated` in `DEMO_MODE`). Paid payroll is locked;
  re-running payroll never changes it. Unpaid payroll can be recalculated after attendance changes.
* PDF payslips mask the bank account and PAN (last 4 characters only).

## Optional GenAI explanation
Open any payslip → **Explain my salary**.
* Default: deterministic explanation from the verified payroll row, each line tagged with its policy id.
* With `ANTHROPIC_API_KEY` set (optional `ANTHROPIC_MODEL`), Claude writes the explanation using only the
  verified figures and `policies.json`. Any number in the reply that isn't in the verified data/policies is
  detected and the response is rejected in favour of the deterministic explanation.

## Configuration (env vars)
`SECRET_KEY`, `SEED_DEMO_DATA`, `DEMO_PASSWORD`, `DEMO_MODE`, `SESSION_COOKIE_SECURE`, `HR_PASSWORD`, `PAYROLL_DB`, `COMPANY_NAME`, `PORT`, `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`.

## Project layout
```
app.py  db.py  payroll.py  pdf.py  explain.py  init_db.py
schema.sql  policies.json  requirements.txt  .env.example
templates/  static/style.css  tests/  payslips/ (generated PDFs, git-ignored)
```
## Notes / extension ideas
Tax is a simple configurable percentage (not statutory slabs); add slab logic in `payroll.compute_payroll`.
Use a production WSGI server (e.g. `gunicorn app:app`), HTTPS and `SESSION_COOKIE_SECURE=1` when deploying.
"# Employee_payroll" 
