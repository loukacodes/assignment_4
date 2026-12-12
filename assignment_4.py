"""Create a program that uses a NoSQL and an SQL database.
Add the attached CSV file as data to your databases so that
1/3 exists in the NoSQL database, 
1/3 exists in the SQL database and 
1/3 exists in both. 
Implement a front where 
a user can search for all data that exists in the databases and individually each database. 
Allow the user to modify the data and implement a replication protocol in your system."""

# Command-line entry point. Usage:
#   python assignment_4.py load [--csv FILE] [--reset]   split the CSV: 1/3 SQL, 1/3 NoSQL, 1/3 both
#   python assignment_4.py serve [--port 5000]           start the web UI (search, edit, replication status)
#   python assignment_4.py replicate                     ship all pending replication entries now
#   python assignment_4.py check                         compare the two copies of the replicated records

import argparse
import json
import sys

from config import DEFAULT_CSV


def cmd_load(args):
    from load_data import load
    load(args.csv, reset=args.reset)


def cmd_serve(args):
    from app import app
    app.run(host="127.0.0.1", port=args.port, debug=False)


def cmd_replicate(_args):
    from replication import replicate_pending
    print(replicate_pending() or "No pending entries.")


def cmd_check(_args):
    from replication import consistency_report
    print(json.dumps(consistency_report(), indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sales transactions across SQL (PostgreSQL) and NoSQL (MongoDB).")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("load", help="load and split the CSV")
    p.add_argument("--csv", default=str(DEFAULT_CSV))
    p.add_argument("--reset", action="store_true", help="drop existing data first")
    p.set_defaults(func=cmd_load)

    p = sub.add_parser("serve", help="start the web UI")
    p.add_argument("--port", type=int, default=5000)
    p.set_defaults(func=cmd_serve)

    sub.add_parser("replicate", help="ship pending replication entries").set_defaults(func=cmd_replicate)
    sub.add_parser("check", help="consistency report").set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
