PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS Employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    emp_code TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    email TEXT,
    phone TEXT,
    department TEXT,
    designation TEXT,
    date_of_joining TEXT NOT NULL,          -- YYYY-MM-DD
    pan TEXT,
    bank_name TEXT,
    bank_account TEXT,
    annual_paid_leave INTEGER NOT NULL DEFAULT 12,
    status TEXT NOT NULL DEFAULT 'Active' CHECK (status IN ('Active','Inactive'))
);

CREATE TABLE IF NOT EXISTS Users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('hr','employee')),
    employee_id INTEGER REFERENCES Employees(id) ON DELETE CASCADE,
    active INTEGER NOT NULL DEFAULT 1
);

-- Versioned: each row is a revision effective from a date (this is the salary history).
CREATE TABLE IF NOT EXISTS Salary_Structure (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES Employees(id) ON DELETE CASCADE,
    effective_from TEXT NOT NULL,           -- YYYY-MM-DD
    basic REAL NOT NULL,
    hra_pct REAL NOT NULL DEFAULT 40,       -- % of basic
    da_pct REAL NOT NULL DEFAULT 10,        -- % of basic
    transport REAL NOT NULL DEFAULT 0,
    medical REAL NOT NULL DEFAULT 0,
    other_allowance REAL NOT NULL DEFAULT 0,
    pf_pct REAL NOT NULL DEFAULT 12,        -- % of basic
    prof_tax REAL NOT NULL DEFAULT 200,     -- fixed monthly
    tax_pct REAL NOT NULL DEFAULT 0,        -- estimated income tax % of taxable pay
    note TEXT,
    created_by INTEGER REFERENCES Users(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS Attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES Employees(id) ON DELETE CASCADE,
    att_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('Present','Absent','Half Day','Paid Leave','Unpaid Leave')),
    UNIQUE (employee_id, att_date)
);

CREATE TABLE IF NOT EXISTS Leave_Requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES Employees(id) ON DELETE CASCADE,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    leave_type TEXT NOT NULL CHECK (leave_type IN ('Paid','Unpaid')),
    reason TEXT,
    days INTEGER NOT NULL,
    paid_days INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending','Approved','Rejected')),
    decided_by INTEGER REFERENCES Users(id),
    decided_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS Payroll (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES Employees(id) ON DELETE CASCADE,
    month TEXT NOT NULL,                    -- YYYY-MM
    structure_id INTEGER NOT NULL REFERENCES Salary_Structure(id),
    working_days INTEGER NOT NULL,
    payable_days REAL NOT NULL,
    lop_days REAL NOT NULL,
    basic REAL NOT NULL, hra REAL NOT NULL, da REAL NOT NULL,
    transport REAL NOT NULL, medical REAL NOT NULL, other_allowance REAL NOT NULL,
    gross REAL NOT NULL,
    pf REAL NOT NULL, prof_tax REAL NOT NULL, income_tax REAL NOT NULL, lop_deduction REAL NOT NULL,
    total_deductions REAL NOT NULL,
    net_pay REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'Generated' CHECK (status IN ('Generated','Paid')),
    paid_on TEXT,
    payment_ref TEXT,
    payment_mode TEXT CHECK (payment_mode IN ('Actual','Simulated')),  -- NULL until paid
    review_flag INTEGER NOT NULL DEFAULT 0,  -- 1 = HR must review before payment (e.g. negative / zero pay)
    review_reason TEXT,
    review_ack_by INTEGER REFERENCES Users(id),
    review_ack_at TEXT,
    proration_note TEXT,                     -- set when a mid-month salary revision was prorated
    generated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (employee_id, month)
);

CREATE TABLE IF NOT EXISTS Payslips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    payroll_id INTEGER UNIQUE NOT NULL REFERENCES Payroll(id) ON DELETE CASCADE,
    payslip_no TEXT UNIQUE NOT NULL,
    pdf_path TEXT NOT NULL,
    generated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- HR must confirm the month's attendance register before any payroll can be marked paid.
CREATE TABLE IF NOT EXISTS Attendance_Review (
    month TEXT PRIMARY KEY,                 -- YYYY-MM
    reviewed_by INTEGER REFERENCES Users(id),
    reviewed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_att_emp_date ON Attendance(employee_id, att_date);
CREATE INDEX IF NOT EXISTS idx_pay_month ON Payroll(month);
