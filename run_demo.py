"""One-command local demo:  python run_demo.py   ->  http://127.0.0.1:5000

Creates synthetic demo data on first run and signs in with:
    HR:       admin   / Demo@12345
    Employee: emp001  / Demo@12345   (emp001 ... emp004)
LOCAL USE ONLY (binds to 127.0.0.1, payments are simulated). For anything hosted, set your own
DEMO_PASSWORD / use `python init_db.py --create-hr <name>` and run app.py (see README).
"""
import os

os.environ.setdefault("SEED_DEMO_DATA", "1")
os.environ.setdefault("DEMO_PASSWORD", "Demo@12345")
os.environ.setdefault("DEMO_MODE", "1")

import app  # noqa: E402  (imports after env is set)

if __name__ == "__main__":
    print("\nSign in at http://127.0.0.1:5000  ->  admin / %s  (or emp001 ... emp004)\n" % os.environ["DEMO_PASSWORD"])
    app.app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)))
