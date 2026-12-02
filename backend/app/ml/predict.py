"""Score all patients at the latest archive cutoff: churn_prob, expected_spend_90d, value_at_risk_rub, SHAP, priority_score."""
import math
import json
from datetime import timedelta
from pathlib import Path
import numpy as np
from psycopg.types.json import Jsonb

from ..analytics.triggers import TRIGGER_URGENCY
from .metrics import normalized_source, publish_metadata, source_mode, use_real_history
from .train_hurdle import (
    CAT_COLS,
    FEATURES,
    SHAP_LABELS_RU,
    SPEND_FEATURES,
    add_peer_interval_ratio,
    add_spend_features,
    build_leak_free_datasets,
    constrain_risk,
    fetch_snapshot,
    has_validation_sample,
    load_calibration,
    train_additional_horizons,
    train_hurdle_models,
)


def _normalize(values: np.ndarray) -> np.ndarray:
    if len(values) == 0:
        return values
    vmax = float(np.percentile(values, 95)) if np.max(values) > 0 else 1.0
    vmax = max(vmax, 1.0)
    return np.clip(values / vmax, 0.0, 1.0)


def _shap_reasons(classifier, pool, limit: int) -> list[list[dict]]:
    scale, _ = classifier.get_scale_and_bias()
    shap_model = classifier.copy()
    shap_model.set_scale_and_bias(1.0, 0.0)
    matrix = shap_model.get_feature_importance(pool, type="ShapValues", thread_count=4)
    reasons = []
    for row in matrix:
        contributions = row[:-1] * scale
        items = []
        for idx in np.argsort(np.abs(contributions))[::-1][:limit]:
            feature = FEATURES[int(idx)]
            value = float(contributions[int(idx)])
            items.append({
                "feature": feature,
                "label_ru": SHAP_LABELS_RU.get(feature, feature),
                "direction": "повышает риск оттока" if value > 0 else "удерживает в клинике",
                "impact": round(value, 4),
            })
        reasons.append(items)
    return reasons


def _heuristic_fallback_score(prod_df) -> tuple[np.ndarray, np.ndarray, list[list[dict]]]:
    """Deterministic fallback when dataset has <40 patients (e.g., 18-card synthetic test)."""
    rec = prod_df["recency_days_paid"].to_numpy(dtype=float)
    empty_r = prod_df["empty_visit_ratio"].to_numpy(dtype=float)
    visits = prod_df["paid_visits_cnt"].to_numpy(dtype=float)
    logits = -1.2 + 0.015 * np.minimum(rec, 365.0) + 0.8 * empty_r - 0.35 * np.log1p(visits)
    probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -10.0, 10.0)))
    avg_checks = prod_df["avg_paid_check"].to_numpy(dtype=float)
    median_check = float(np.median(avg_checks[avg_checks > 0])) if np.any(avg_checks > 0) else 5000.0
    spend = np.where(avg_checks > 0, avg_checks, median_check)
    reasons_all = []
    for i in range(len(prod_df)):
        reasons_all.append([
            {
                "feature": "recency_days_paid",
                "label_ru": SHAP_LABELS_RU["recency_days_paid"],
                "direction": "повышает риск оттока" if rec[i] > 60 else "удерживает в клинике",
                "impact": round(float(0.015 * (rec[i] - 60.0)), 3),
            },
            {
                "feature": "paid_visits_cnt",
                "label_ru": SHAP_LABELS_RU["paid_visits_cnt"],
                "direction": "удерживает в клинике" if visits[i] >= 2 else "повышает риск оттока",
                "impact": round(float(-0.35 * math.log1p(visits[i])), 3),
            },
            {
                "feature": "empty_visit_ratio",
                "label_ru": SHAP_LABELS_RU["empty_visit_ratio"],
                "direction": "повышает риск оттока" if empty_r[i] > 0.2 else "удерживает в клинике",
                "impact": round(float(0.8 * empty_r[i]), 3),
            },
        ])
    return probs, spend, reasons_all


def read_demo_bundle(folder: Path, cutoff: str, patients: int, visits: int) -> dict | None:
    from catboost import CatBoostClassifier, CatBoostError, CatBoostRegressor

    try:
        metrics = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
        if (
            normalized_source(metrics.get("data_source")) != "demo" or metrics.get("archive_end") != cutoff
            or metrics.get("archive_patients") != patients or metrics.get("archive_visits") != visits
            or metrics.get("spend_features") != SPEND_FEATURES or metrics.get("features") != FEATURES
        ):
            return None
        clf = CatBoostClassifier().load_model(str(folder / "churn_90d.cbm"))
        reg = CatBoostRegressor().load_model(str(folder / "spend_90d.cbm"))
        horizons = {days: CatBoostClassifier().load_model(str(folder / f"churn_{days}d.cbm"))
                    for days in (30, 180)}
        return {"clf": clf, "reg": reg, "metrics": metrics, "classifiers": horizons}
    except (OSError, ValueError, CatBoostError):
        return None


def fit_and_score_mart(cur, demo_models: Path | None = None, trained_bundle=None) -> dict:
    """Train leak-free CatBoost Hurdle (or safe fallback on tiny synthetic data) and update ilfa.patient_analytics_mart."""
    use_real_history(cur)
    last_dt, patients, visits, demo_only = cur.execute(
        """SELECT MAX(visit_date), COUNT(DISTINCT patient_id), COUNT(*),
                  BOOL_AND(source_filename LIKE 'demo-visit-%') FROM visits"""
    ).fetchone()
    if not last_dt:
        return {"mode": "unavailable", "scored": 0}

    prod_df = fetch_snapshot(cur, last_dt, "prod")
    if prod_df.empty:
        return {"mode": "unavailable", "scored": 0}

    bundle = trained_bundle or (read_demo_bundle(demo_models, str(last_dt), patients, visits) if demo_models and demo_only else None)
    if bundle is None:
        val_train_df, valid_df, prod_train_df, _ = build_leak_free_datasets(cur)
        corrections = {}
        if has_validation_sample(val_train_df, valid_df):
            corrections = {
                "validation_correction": load_calibration(cur, last_dt - timedelta(days=90), fit_spend_correction=True),
                "production_correction": load_calibration(cur, last_dt, fit_spend_correction=True),
            }
        bundle = train_hurdle_models(val_train_df, valid_df, prod_train_df, **corrections)
    extra_risks = {}
    horizon_reasons = [{} for _ in range(len(prod_df))]
    if bundle is not None:
        from catboost import Pool

        clf = bundle["clf"]
        reg = bundle["reg"]
        prod_df = add_peer_interval_ratio(prod_df)
        prod_pool = Pool(prod_df[FEATURES], cat_features=CAT_COLS)
        probs = clf.predict_proba(prod_pool, thread_count=4)[:, 1]

        if reg is not None:
            spend_frame = add_spend_features(prod_df)
            predicted_log = np.clip(reg.predict(spend_frame[SPEND_FEATURES], thread_count=4), 0.0, 14.0)
            expected_spend = np.maximum(0, np.exp(predicted_log) * bundle["metrics"]["production_smearing_factor"] - 1)
        else:
            avg_c = prod_df["avg_paid_check"].to_numpy(dtype=float)
            med_c = float(np.median(avg_c[avg_c > 0])) if np.any(avg_c > 0) else 5000.0
            expected_spend = np.where(avg_c > 0, avg_c, med_c)

        reasons_all = _shap_reasons(clf, prod_pool, limit=3)
        mode = "catboost_hurdle"
        metrics = bundle["metrics"]
    else:
        probs, expected_spend, reasons_all = _heuristic_fallback_score(prod_df)
        mode = "fallback_baseline"
        metrics = {"note": "Dataset too small for sliding CatBoost; heuristic fallback applied."}

    rounded_probs = probs.round(5)
    if bundle is not None or len(prod_df) >= 15:
        if bundle is not None and "classifiers" in bundle:
            classifiers = bundle["classifiers"]
        else:
            classifiers, metrics["horizons"] = train_additional_horizons(cur, last_dt)
        if classifiers:
            from catboost import Pool

            if bundle is None:
                features = add_peer_interval_ratio(prod_df)
                prod_pool = Pool(features[FEATURES], cat_features=CAT_COLS)
            for days, classifier in classifiers.items():
                raw_risk = classifier.predict_proba(prod_pool, thread_count=4)[:, 1]
                risk = constrain_risk(days, raw_risk, probs) if bundle is not None else raw_risk
                extra_risks[days] = risk.round(5).tolist()
                factors = _shap_reasons(classifier, prod_pool, limit=1)
                for idx, (aligned, factor) in enumerate(zip(risk != raw_risk, factors)):
                    horizon_reasons[idx][str(days)] = (
                        {"aligned_to_90d": True} if aligned else {"factor": factor[0]}
                    )
        if bundle is not None:
            metrics["published_order_violations"] = sum(
                int(np.count_nonzero(np.asarray(risks) != constrain_risk(days, np.asarray(risks), rounded_probs)))
                for days, risks in extra_risks.items()
            )

    mart_meta = {
        int(pid): (trigger, float(ltv or 0), segment, float(annual or 0))
        for pid, trigger, ltv, segment, annual in cur.execute(
            "SELECT patient_id, trigger_code, ltv_actual, business_segment, ltv_conditional FROM patient_analytics_mart"
        )
    }
    meta = [mart_meta.get(int(pid), (None, 0.0, None, 0.0)) for pid in prod_df["patient_id"]]
    spend = add_spend_features(prod_df)
    avg_check = spend["avg_paid_check"].to_numpy(dtype=float)
    median_check = spend["category_median_check"].to_numpy(dtype=float)
    cap = np.maximum(avg_check * 1.25, median_check)
    high_value = np.array([trigger in {"IMPLANT_NO_CROWN", "ORTHO_CONTROL", "ENDO_FOLLOWUP"}
                           for trigger, _, _, _ in meta])
    expected_spend = np.where(high_value, expected_spend, np.minimum(expected_spend, cap))
    weights = np.array([
        {"Разовые (ушедшие)": 0.30, "Профилактика и новые": 0.60}.get(segment, 1) if not trigger else 1
        for trigger, _, segment, _ in meta
    ])
    var_rub = probs * expected_spend * weights
    segment_rows = {}
    for index, (_, _, segment, annual) in enumerate(meta):
        indices, annual_sum = segment_rows.get(segment, ([], 0.0))
        indices.append(index)
        segment_rows[segment] = (indices, annual_sum + annual)
    capped_segments = 0
    for indices, annual_sum in segment_rows.values():
        total = var_rub[indices].sum()
        if total > annual_sum:
            capped_segments += 1
            var_rub[indices] = np.floor(var_rub[indices] * (annual_sum / total) * 100) / 100
    metrics["risk_capped_segments"] = capped_segments
    metrics = publish_metadata(metrics, source_mode(cur), patients, visits)
    urgencies = np.array([
        TRIGGER_URGENCY.get(trigger, 0.35) for trigger, _, _, _ in meta
    ], dtype=float)
    ltvs = np.array([
        ltv for _, ltv, _, _ in meta
    ], dtype=float)

    priority = 100.0 * (0.40 * _normalize(var_rub) + 0.35 * urgencies + 0.25 * _normalize(ltvs))

    updates = []
    risk_30d = extra_risks.get(30, [None] * len(prod_df))
    risk_180d = extra_risks.get(180, [None] * len(prod_df))
    for idx, pid in enumerate(prod_df["patient_id"]):
        updates.append((
            float(rounded_probs[idx]),
            risk_30d[idx],
            risk_180d[idx],
            mode,
            last_dt,
            round(float(expected_spend[idx]), 2),
            round(float(var_rub[idx]), 2),
            Jsonb(reasons_all[idx]),
            Jsonb(horizon_reasons[idx]),
            round(float(priority[idx]), 2),
            int(pid),
        ))

    cur.executemany(
        """UPDATE patient_analytics_mart
        SET churn_prob = %s,
            churn_prob_30d = %s,
            churn_prob_180d = %s,
            churn_90d_method = %s,
            forecast_as_of = %s,
            expected_spend_90d = %s,
            value_at_risk_rub = %s,
            top_shap_reasons = %s,
            horizon_shap_reasons = %s,
            priority_score = %s,
            updated_at = now()
        WHERE patient_id = %s""",
        updates,
    )
    return {"mode": mode, "scored": len(updates), "metrics": metrics}
