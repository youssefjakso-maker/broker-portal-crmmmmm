"""Broker Portal v18 — scheduled automatic backup.

Usage (Windows Task Scheduler or cron, daily):
    python backup_portal_v18.py [--data-dir <path>] [--out-dir <path>] [--keep 14]

What it does:
  1. Copies data/broker_portal.db (SQLite) + data/uploads/ into a timestamped
     folder under <out-dir>/broker-portal-backup-YYYYMMDD-HHMMSS/.
  2. Verifies the backup: opens the copied DB read-only and counts listings,
     clients and users; fails loudly if the DB is unreadable or counts are 0
     while the live DB is non-empty.
  3. Writes a line to data/backup.log (success or FAILURE) — the FAILURE line
     is the failure alert: the admin dashboard surfaces the latest backup
     status from this log, and the script exits non-zero so a scheduler can
     alert on it.
  4. Prunes backups older than --keep days (default 14).

It never touches the live database and never deletes the live data folder.
The portal must be idle for a consistent SQLite copy; for a fully consistent
snapshot stop the portal first (run_portal.bat stop / close the window).
"""
import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent


def log_line(data_dir, message):
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n"
    try:
        with (data_dir / "backup.log").open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass
    print(line.strip(), flush=True)


def verify(db_path, live_counts):
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    try:
        counts = {}
        for table in ("listings", "clients", "users"):
            try:
                counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                counts[table] = -1
        for table, live in live_counts.items():
            if counts.get(table, -1) < 0:
                return False, f"backup DB missing table {table}"
            if live > 0 and counts[table] == 0:
                return False, f"backup DB has 0 {table} but live has {live}"
        return True, str(counts)
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser(description="Broker Portal automatic backup (v18)")
    ap.add_argument("--data-dir", default=str(BASE / "data"))
    ap.add_argument("--out-dir", default=str(BASE / "backups"))
    ap.add_argument("--keep", type=int, default=14)
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)
    live_db = data_dir / "broker_portal.db"
    if not live_db.exists():
        log_line(data_dir, "BACKUP FAILURE: live database not found: " + str(live_db))
        return 2
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = out_dir / f"broker-portal-backup-{stamp}"
    try:
        dest.mkdir(parents=True, exist_ok=False)
        shutil.copy2(live_db, dest / "broker_portal.db")
        uploads = data_dir / "uploads"
        if uploads.exists():
            shutil.copytree(uploads, dest / "uploads", dirs_exist_ok=True)
        live_counts = {}
        conn = sqlite3.connect(f"file:{live_db}?mode=ro", uri=True, timeout=10)
        try:
            for table in ("listings", "clients", "users"):
                live_counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        finally:
            conn.close()
        ok, detail = verify(dest / "broker_portal.db", live_counts)
        if not ok:
            log_line(data_dir, f"BACKUP FAILURE: verification failed for {dest}: {detail}")
            return 3
        log_line(data_dir, f"BACKUP OK: {dest} counts={detail}")
        # Prune old backups.
        cutoff = datetime.now().timestamp() - args.keep * 86400
        for child in out_dir.iterdir():
            if child.is_dir() and child.name.startswith("broker-portal-backup-"):
                if child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
                    log_line(data_dir, f"BACKUP PRUNE: removed old backup {child.name}")
        return 0
    except Exception as exc:  # noqa: BLE001 - backup must report, not crash silently
        log_line(data_dir, f"BACKUP FAILURE: {exc}")
        return 4


if __name__ == "__main__":
    sys.exit(main())
