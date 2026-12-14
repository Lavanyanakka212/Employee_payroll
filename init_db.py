"""Create the SQLite database.

Usage:
  python init_db.py                  # empty database (tables only)
  python init_db.py --seed-demo      # + synthetic demo employees (password: $DEMO_PASSWORD or random, printed once)
  python init_db.py --create-hr NAME # + one HR login; password from $HR_PASSWORD or an interactive prompt
"""
import getpass
import os
import sys

import db

if __name__ == "__main__":
    args = sys.argv[1:]
    db.init_db(seed="--seed-demo" in args)
    if "--create-hr" in args:
        i = args.index("--create-hr")
        if i + 1 >= len(args):
            sys.exit("--create-hr needs a username")
        pw = os.environ.get("HR_PASSWORD") or getpass.getpass("HR password (min 8 chars): ")
        db.create_hr_user(args[i + 1], pw)
        print("HR user created.")
    print("Database ready at", db.DB_PATH)
