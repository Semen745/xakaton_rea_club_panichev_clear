"""Read-only reconciliation of source XLS folder against loaded visits & Bronze visit_raw_private."""
import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
from backend.app.db import connect
from backend.app.etl.etl import EXTENSIONS
from backend.app.etl.parser import parse_file


def verify(folder: Path) -> dict:
    with connect() as db:
        raw = {
            h: (header, total, n)
            for h, header, total, n in db.execute(
                "SELECT source_sha256, raw_header_json, total_visit_sum, services_count "
                "FROM visits LEFT JOIN visit_raw_private USING (visit_id)"
            )
        }
    stats = Counter()
    amount = Decimal(0)
    for f in folder.rglob("*"):
        if not f.is_file() or f.suffix.lower() not in EXTENSIONS:
            continue
        stats["source_files"] += 1
        parsed = parse_file(f)
        if parsed.error or parsed.digest not in raw:
            stats["unreadable_or_missing"] += 1
            continue
        c = parsed.card
        expected = (json.loads(json.dumps(c["raw"]["header"], default=str)), c["total"], len(c["lines"]))
        if raw[parsed.digest] != expected:
            stats["mismatches"] += 1
        else:
            stats["matched_headers_counts_amounts"] += 1
        stats["service_lines"] += len(c["lines"])
        amount += c["total"] or 0
    return dict(**stats, source_amount=str(amount))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder", type=Path)
    res = verify(ap.parse_args().folder)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    raise SystemExit(0 if res.get("source_files") and res.get("matched_headers_counts_amounts") == res.get("source_files") else 2)
