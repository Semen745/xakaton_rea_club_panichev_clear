"""Structural audit of the original BIFF8 XLS visit archive (aggregate-only, 0 PII)."""
import argparse
from collections import Counter
from datetime import datetime
from decimal import Decimal
from io import StringIO
import json
from pathlib import Path
import random
import re
import xlrd

LABELS = ("№", "Дата визита", "Склад", "Фамилия", "Имя", "Пол", "Контрагент", "Автор", "Комментарий", "", "Товары и услуги", "Наименование")
COLUMNS = ("Наименование", "Врач", "Количество", "Цена", "Сумма")


def audit(source: Path) -> dict:
    counts, hist, populated = Counter(), Counter(), Counter()
    samples = []
    amount = Decimal(0)
    for f in sorted(source.rglob("*.xls")):
        counts["files"] += 1
        try:
            book = xlrd.open_workbook(f, formatting_info=True, logfile=StringIO())
            counts["xls_books"] += 1
            counts["sheets"] += book.nsheets
            s = book.sheet_by_index(0)
            if book.nsheets != 1 or s.nrows < 12 or s.ncols != 5 or tuple(s.col_values(0)[:12]) != LABELS or tuple(s.row_values(11)) != COLUMNS:
                counts["other_layout"] += 1
                book.release_resources()
                continue
            counts["matching_layout"] += 1
            m = re.fullmatch(r"Визит № (\d+)\.xls", f.name, re.I)
            counts["numeric_filename"] += bool(m)
            counts["matching_visit_no"] += bool(m and int(m.group(1)) == s.cell_value(0, 1))
            for ix, lbl in enumerate(LABELS[:9]):
                populated[lbl] += s.cell_value(ix, 1) != ""
            d = datetime.strptime(s.cell_value(1, 1), "%d.%m.%Y").date().isoformat()
            lines = s.nrows - 12
            hist[lines] += 1
            amount += sum((Decimal(str(x)).quantize(Decimal(".01")) for x in s.col_values(4)[12:]), Decimal(0))
            samples.append((d, lines, f.stat().st_size))
            book.release_resources()
        except Exception:
            counts["unreadable_or_invalid_layout_values"] += 1
    samples.sort()
    rng = random.Random(20261125)
    strata = []
    for i in range(3):
        group = samples[i * len(samples) // 3 : (i + 1) * len(samples) // 3]
        if not group:
            continue
        ordered = sorted(group, key=lambda x: (x[1], x[2], x[0]))
        picks = [ordered[0], ordered[-1], *rng.sample(ordered[1:-1], min(4, len(ordered[1:-1])))] if len(ordered) > 1 else ordered
        strata.append({"period": i + 1, "start": group[0][0], "end": group[-1][0], "selected": len(picks)})
    return {
        "counts": dict(counts),
        "header_populated": dict(populated),
        "rows_hist": dict(sorted(hist.items())),
        "sample": strata,
        "source_service_rows": sum(n * k for k, n in hist.items()),
        "source_amount": str(amount),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    args.output.write_text(json.dumps(audit(args.folder), ensure_ascii=False, indent=2), encoding="utf-8")
