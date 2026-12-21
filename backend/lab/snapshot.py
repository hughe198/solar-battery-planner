"""Copy the live database into the lab, with nothing that could reach the inverter.

    python -m lab.snapshot [--source solar.db] [--out ../lab/data/snapshot.db]

The Fox key is replaced by a placeholder (it was encrypted with a secret the lab never has,
but it's removed anyway), automation is switched off, and the saved schedules are cleared.
Readings, weather, the tariff, the battery and the user's day marks are kept.
"""

import argparse
import shutil
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = REPO / "backend" / "solar.db"
DEFAULT_OUT = REPO / "lab" / "data" / "snapshot.db"
PLACEHOLDER_KEY = "lab-snapshot-no-key"


def scrub(path: Path) -> None:
    db = sqlite3.connect(path)
    try:
        db.execute(
            "UPDATE fox_ess_connections SET api_key_encrypted = ?, api_key_hint = 'lab'",
            (PLACEHOLDER_KEY,),
        )
        db.execute(
            "UPDATE inverter_controls SET auto_apply = 0, last_minute_day = NULL, "
            "original_schedule = NULL, written_groups = NULL, written_schedule = NULL, "
            "test_baseline = NULL, test_groups = NULL"
        )
        db.commit()
        db.execute("VACUUM")
    finally:
        db.close()


def check(path: Path) -> None:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        keys = {k for (k,) in db.execute("SELECT api_key_encrypted FROM fox_ess_connections")}
        if keys - {PLACEHOLDER_KEY}:
            raise SystemExit(f"{path} still holds a Fox key: not safe for the lab")
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    # sqlite's backup copies a consistent database even while the app has it open.
    src = sqlite3.connect(f"file:{args.source}?mode=ro", uri=True)
    dst = sqlite3.connect(args.out)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    scrub(args.out)
    check(args.out)
    db = sqlite3.connect(f"file:{args.out}?mode=ro", uri=True)
    first, last, rows = db.execute(
        "SELECT min(start), max(start), count(*) FROM usage_records"
    ).fetchone()
    db.close()
    print(f"Snapshot {args.out}: {rows} half hours, {first[:10]} to {last[:10]}; Fox key removed.")


if __name__ == "__main__":
    main()
