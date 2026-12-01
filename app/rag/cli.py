"""Load course files into PostgreSQL and search their indexed fragments."""

import argparse
import json
import logging
import time
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from app import DATA_DIR
from app.backend.db.connection import connect, database_url, initialize

from .indexing import vector_index
from .ingestion.pipeline import LOG, Engine, scan
from .retrieval import active_versions, backfill_parents, search, vector_index_for


def main():
    load_dotenv(DATA_DIR.parent / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("init-db")
    commands.add_parser("courses")
    commands.add_parser("index")
    for name in ("ingest", "watch"):
        command = commands.add_parser(name)
        command.add_argument("--root", type=Path, default=DATA_DIR / "raw")
        command.add_argument("--store", type=Path, default=DATA_DIR / "storage" / "originals")
        command.add_argument("--ocr", action="store_true")
        if name == "watch":
            command.add_argument("--interval", type=float, default=5)
    command = commands.add_parser("search")
    command.add_argument("--course", required=True)
    command.add_argument("--group")
    command.add_argument("--query", required=True)
    command.add_argument("--through-date", type=date.fromisoformat)
    command.add_argument("--limit", type=int, default=6)
    command.add_argument("--json", action="store_true")
    args = parser.parse_args()
    dsn = database_url()
    if not dsn:
        parser.error("Set LECTRA_DATADATA_DIR_URL in .env or in the environment")
    if args.cmd == "init-db":
        from app.agent.checkpoints import setup_checkpoints

        initialize(dsn, setup_checkpoints=setup_checkpoints)
        return 0
    if args.cmd == "watch" and args.interval <= 0:
        parser.error("interval must be positive")
    if args.cmd == "search" and (not args.query.strip() or not 1 <= args.limit <= 100):
        parser.error("query must be nonempty; limit 1..100")
    if not vector_index.enabled() and (args.cmd == "index" or (args.cmd == "search" and args.through_date)):
        parser.error("Set LECTRA_QDRANT_URL to use the hybrid index")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with connect(dsn, autocommit=True) as connection:
        if args.cmd == "search":
            query, options = args.query, {}
            unanchored = False
            if vector_index.enabled():
                from app.agent.query_planner import make_plan

                query = args.query[:400]
                plan = make_plan(query, instructions=args.query, lesson={"day": str(args.through_date)}
                                 if args.through_date else None)
                options = {"strategy": plan.strategy, "queries": plan.queries, "cutoff": args.through_date}
                unanchored = plan.restrict_to_covered and not args.through_date
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                rows = [] if unanchored else search(connection, args.course, query, args.limit, group=args.group, **options)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for row in rows:
                    location = ", ".join(map(str, row["pages"])) or "—"
                    label = row["relative_path"] or row["title"]
                    section = " / ".join(row["headings"])
                    print(f"\n[{row['id']}] {label} | {location}")
                    if section:
                        print(section)
                    print(row.get("parent_context") or row["body"])
        elif args.cmd == "index":
            with connection.transaction():
                backfill_parents(connection)
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                versions = active_versions(connection)
                if versions:
                    vector_index_for(connection).sync(connection, versions)
            print(json.dumps({"active_versions": len(versions)}))
        elif args.cmd == "courses":
            rows = connection.execute(
                """SELECT c.id AS course_id, c.name, count(d.id) AS documents
                   FROM courses c LEFT JOIN documents d ON d.course_id = c.id AND d.archived_at IS NULL
                   GROUP BY c.id ORDER BY c.id""",
            ).fetchall()
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            root, store = args.root.resolve(), args.store.resolve()
            if root == store or root in store.parents:
                parser.error("store must be outside the source root")
            if not root.is_dir():
                parser.error(f"source directory does not exist: {root}")
            engine = Engine(ocr=args.ocr)
            cache, failed = {}, {}
            if args.cmd == "ingest":
                counts = scan(connection, engine, root, store, cache, failed)
                print(json.dumps(counts, ensure_ascii=False))
                return int(counts["failed"] > 0)
            stable = {}
            try:
                while True:
                    counts = scan(connection, engine, root, store, cache, failed, stable)
                    if any(counts[key] for key in ("indexed", "reused", "failed")):
                        LOG.info("Scan: %s", dict(counts))
                    time.sleep(args.interval)
            except KeyboardInterrupt:
                return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
