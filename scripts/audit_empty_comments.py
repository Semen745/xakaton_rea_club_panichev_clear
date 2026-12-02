"""Aggregate-only audit of comments on empty visit cards (no raw text printed)."""
import argparse
from collections import Counter
import json
from pathlib import Path
from backend.app.etl.parser import parse_file


def audit(folder: Path) -> dict:
    counts = Counter()
    blank = errors = 0
    for path in sorted(folder.rglob("*.xls")):
        r = parse_file(path)
        if r.error:
            errors += 1
        elif not r.card["lines"]:
            counts[r.card["empty_reason"]] += 1
            blank += not bool((r.card["raw"]["comment"] or "").strip())
    return {"empty": sum(counts.values()), "missing_comment": blank, "parse_errors": errors, "reasons": dict(counts)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cards", type=Path)
    print(json.dumps(audit(ap.parse_args().cards), ensure_ascii=False, indent=2))
