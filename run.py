"""Start the Regional OSINT Watch dashboard.

    python run.py                 # dashboard on http://127.0.0.1:8000, collects every 30 min
    python run.py --port 9000
    python run.py --collect-once  # just run the collectors once and exit (e.g. from Task Scheduler/cron)
"""
import argparse
import logging

import uvicorn

from osint.analyzer import Taxonomy
from osint.collectors import Collector
from osint.db import Database


def main():
    ap = argparse.ArgumentParser(description="Regional OSINT Watch")
    ap.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to reach it from other PCs on your LAN")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--collect-once", action="store_true", help="collect once and exit")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.collect_once:
        print(Collector(Database(), Taxonomy.load()).run_all())
        return

    from osint.app import create_app
    print(f"\n  Regional OSINT Watch -> http://{args.host}:{args.port}\n")
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
