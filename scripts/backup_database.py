"""Create a verified SQLite snapshot, or restore one to a NEW path.

Usage: python scripts/backup_database.py SOURCE DESTINATION
The same operation can restore a backup. Never overwrites an existing destination.
Uses SQLite's backup API so an active WAL database is copied consistently.
"""
from __future__ import annotations

from contextlib import closing
import argparse
import os
from pathlib import Path
import sqlite3
import tempfile


def snapshot(source: Path, destination: Path) -> None:
    source, destination = source.resolve(strict=True), destination.absolute()
    if destination.exists():
        raise FileExistsError("Destination exists; choose a new path")
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".veil-backup-", dir=destination.parent)
    os.close(fd)  # mkstemp creates owner-only permissions
    temp = Path(temporary)
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(temp)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("Backup integrity check failed")
        with temp.open("rb") as stream:
            os.fsync(stream.fileno())
        # Atomic, no-overwrite publication, even if another process created destination.
        os.link(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    snapshot(args.source, args.destination)
    print("SQLite snapshot verified and saved. Store it privately and test restoration before deployment.")


if __name__ == "__main__":
    main()
