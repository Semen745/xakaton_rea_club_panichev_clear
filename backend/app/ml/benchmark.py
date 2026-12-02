"""Offline model experiment runner (depth 3 vs 4, with/without peer_interval & cadence) directly on PostgreSQL."""
import argparse
import json
from datetime import timedelta
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from ..db import connect
from ..paths import ARTIFACTS_DIR
from .train_hurdle import (
    CAT_COLS,
    FEATURES,
    add_peer_interval_ratio,
    build_leak_free_datasets,
    load_calibration,
    precision_at_k,
    validate_churn,
)


def run_experiments(demo: bool = False) -> dict:
    from catboost import CatBoostClassifier, Pool

    with connect() as db, db.cursor() as cur:
        source = "postgresql"
        if demo:
            from .demo_data import load_demo

            load_demo(cur)
            source = "synthetic"
        elif cur.execute(
            "SELECT NOT EXISTS (SELECT 1 FROM visits WHERE source_filename NOT LIKE 'demo-visit-%')"
        ).fetchone()[0]:
            source = "synthetic"
        val_train, valid, _, last = build_leak_free_datasets(cur, include_refit=False)
        calibration = load_calibration(cur, last - timedelta(days=90)) if last else {}
    if val_train.empty or valid.empty:
        raise RuntimeError("INSUFFICIENT_HISTORY_FOR_BENCHMARK")

    tr = add_peer_interval_ratio(val_train)
    va = add_peer_interval_ratio(valid)
    y_val = va["y_churn_90d"].to_numpy(dtype=int)
    rec = va["recency_days_paid"].to_numpy(dtype=float)

    base_feats = [f for f in FEATURES if f not in ("recency_to_interval_ratio", "peer_interval_ratio")]
    variants = {
        "catboost_base_d4": (base_feats, 4),
        "catboost_full_d4": (FEATURES, 4),
        "catboost_full_d3": (FEATURES, 3),
    }

    report = {
        "data_source": source,
        "valid_cutoff": str(va["cutoff_date"].iloc[0]),
        "train_rows": int(len(tr)),
        "valid_rows": int(len(va)),
        "baseline_recency": {
            "roc_auc": round(float(roc_auc_score(y_val, rec)), 4),
            "precision_at_50": round(precision_at_k(y_val, rec, 50), 4),
            "precision_at_100": round(precision_at_k(y_val, rec, 100), 4),
        },
        "models": {},
        "temporal_calibration": validate_churn(tr, va, calibration),
    }
    for name, (cols, depth) in variants.items():
        cats = [c for c in CAT_COLS if c in cols]
        clf = CatBoostClassifier(
            iterations=350, learning_rate=0.04, depth=depth, l2_leaf_reg=6.0,
            random_seed=42, thread_count=4, verbose=False, allow_writing_files=False,
        )
        clf.fit(Pool(tr[cols], tr["y_churn_90d"], cat_features=cats))
        p = clf.predict_proba(Pool(va[cols], cat_features=cats), thread_count=4)[:, 1]
        report["models"][name] = {
            "roc_auc": round(float(roc_auc_score(y_val, p)), 4),
            "pr_auc": round(float(average_precision_score(y_val, p)), 4),
            "brier": round(float(brier_score_loss(y_val, p)), 4),
            "precision_at_50": round(precision_at_k(y_val, p, 50), 4),
            "precision_at_100": round(precision_at_k(y_val, p, 100), 4),
        }

    folder = ARTIFACTS_DIR / "ml"
    out = (folder / "validation-demo" if demo else folder) / "benchmark.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Use temporary synthetic visits.")
    print(json.dumps(run_experiments(parser.parse_args().demo), ensure_ascii=False, indent=2))
