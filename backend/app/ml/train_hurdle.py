"""Train CatBoost models for non-return and conditional spending over 90 days.

Two-phase discipline:
  1) Honest Holdout Validation at valid_cutoff = last_dt - 90d:
     Training slices end strictly at <= valid_cutoff - 90d so ALL training 90-day outcomes
     have already matured before the validation cutoff (zero target-window overlap).
  2) Production Refit for inference at last_dt:
     After recording honest metrics, refit on all matured slices up to last_dt - 90d so live
     scoring uses the freshest patient history.
"""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, brier_score_loss, mean_squared_error, roc_auc_score
from sklearn.linear_model import LogisticRegression

from ..paths import ML_ARTIFACTS_DIR, ML_DIR
from .metrics import publish_metadata, source_mode, use_real_history
from ..etl.classify import IMPL, ORTH, PROS

CAT_COLS = ["last_service_category", "last_service_subcategory"]
NUM_COLS = [
    "total_visits_cut", "paid_visits_cnt", "empty_visits_cnt", "empty_visit_ratio",
    "noshow_cancel_cnt", "recency_days_paid", "tenure_days", "ltv_actual_cut",
    "avg_paid_check", "max_paid_check", "avg_interval_days", "median_gap_days",
    "recency_to_interval_ratio", "peer_interval_ratio", "visits_trend_90_vs_prev90",
    "last_visit_was_empty", "distinct_categories_cnt", "distinct_doctors_cnt",
    "has_kids_profile_flag", "active_ortho_flag", "unfinished_implant_flag",
]
FEATURES = NUM_COLS + CAT_COLS
SPEND_FEATURES = FEATURES + [
    "log_avg_paid_check", "log_ltv_actual", "log_last_paid_check",
    "category_median_check", "high_value_category",
]
EXTRA_HORIZONS = (30, 180)

SHAP_LABELS_RU = {
    "recency_days_paid": "Давность последнего платного визита",
    "recency_to_interval_ratio": "Нарушение привычного интервала визитов",
    "peer_interval_ratio": "Пауза между визитами по сравнению с пациентами того же направления",
    "median_gap_days": "Медианный интервал между визитами пациента",
    "visits_trend_90_vs_prev90": "Снижение частоты визитов за последние 90 дн.",
    "empty_visit_ratio": "Высокая доля пустых визитов без услуг",
    "noshow_cancel_cnt": "Отмены или неявки в истории",
    "last_visit_was_empty": "Последняя запись была пустой (без услуг)",
    "active_ortho_flag": "Активный этап ортодонтического лечения",
    "unfinished_implant_flag": "Незавершённый этап имплантации (нет коронки)",
    "last_service_category": "Специфика последней категории услуги",
    "last_service_subcategory": "Текущий клинический этап лечения",
    "distinct_categories_cnt": "Широта направлений лечения в клинике",
    "distinct_doctors_cnt": "Количество врачей в истории пациента",
    "ltv_actual_cut": "Начисления за все прошлые визиты",
    "avg_paid_check": "Средний чек платного визита",
    "max_paid_check": "Максимальный чек в истории",
    "tenure_days": "Длительность наблюдения в клинике",
    "paid_visits_cnt": "Число оплачиваемых визитов",
    "total_visits_cut": "Общее число визитов",
    "empty_visits_cnt": "Число пустых карточек",
    "avg_interval_days": "Средний интервал между визитами",
    "has_kids_profile_flag": "Детский профиль (стоматология/ортодонтия)",
}


def fetch_snapshot(cur, cutoff_date, split_name: str, horizon_days: int = 90) -> pd.DataFrame:
    sql = (ML_DIR / "features.sql").read_text(encoding="utf-8")
    cur.execute(sql, {"cutoff_date": cutoff_date, "split_name": split_name, "horizon_days": horizon_days})
    cols = [d.name for d in cur.description]
    rows = cur.fetchall()
    df = pd.DataFrame(rows, columns=cols).rename(columns={
        "y_churn": f"y_churn_{horizon_days}d",
        "y_future_spend": f"y_future_spend_{horizon_days}d",
    })
    for col in (*NUM_COLS, "last_paid_check"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    for col in CAT_COLS:
        if col in df.columns:
            df[col] = df[col].fillna("UNKNOWN").astype(str)
    return df


def add_spend_features(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    for column, name in (("avg_paid_check", "log_avg_paid_check"),
                         ("ltv_actual_cut", "log_ltv_actual"),
                         ("last_paid_check", "log_last_paid_check")):
        out[name] = np.log1p(out[column].clip(lower=0))
    out["category_median_check"] = 0.0
    for _, snapshot in out.groupby("cutoff_date", sort=False):
        clinic_checks = snapshot.loc[snapshot["avg_paid_check"] > 0, "avg_paid_check"].to_numpy()
        clinic_median = float(np.median(clinic_checks)) if len(clinic_checks) else 0.0
        for _, category in snapshot.groupby("last_service_category", sort=False):
            paid = category.loc[category["avg_paid_check"] > 0, "avg_paid_check"].sort_values()
            values = paid.to_numpy()
            count = len(values)
            out.loc[category.index, "category_median_check"] = float(np.median(values)) if count else clinic_median
            if count > 1:
                # Map the two middle ranks after removing the current patient's check.
                rank = np.arange(count)
                lower, upper = (count - 2) // 2, (count - 1) // 2
                out.loc[paid.index, "category_median_check"] = (
                    values[lower + (rank <= lower)] + values[upper + (rank <= upper)]
                ) / 2
            elif count == 1:
                other_checks = snapshot.loc[(snapshot.index != paid.index[0]) & (snapshot["avg_paid_check"] > 0), "avg_paid_check"]
                out.loc[paid.index, "category_median_check"] = float(other_checks.median()) if len(other_checks) else 0.0
    out["high_value_category"] = out["last_service_category"].isin([IMPL, ORTH, PROS]).astype(int)
    return out


def add_peer_interval_ratio(frame: pd.DataFrame) -> pd.DataFrame:
    """Estimate visit cadence using only history visible in the same snapshot."""
    out = frame.reset_index(drop=True).copy()
    out["peer_interval_ratio"] = out["recency_to_interval_ratio"].astype(float)
    for _, snapshot in out.groupby("cutoff_date", sort=False):
        peers = snapshot[snapshot["median_gap_days"] > 0]
        default_gap = float(peers["median_gap_days"].median()) if len(peers) else 45.0
        peer_gaps = peers.groupby("last_service_category")["median_gap_days"].median()
        cold = snapshot[snapshot["median_gap_days"] <= 0]
        gaps = cold["last_service_category"].map(peer_gaps).fillna(default_gap).clip(lower=7.0)
        out.loc[cold.index, "peer_interval_ratio"] = (cold["recency_days_paid"] / gaps).round(3)
    return out


def precision_at_k(y_true, y_score, k: int = 100) -> float:
    k_eff = min(k, len(y_true))
    if k_eff == 0:
        return 0.0
    order = np.argsort(y_score)[::-1][:k_eff]
    return float(np.mean(np.asarray(y_true)[order]))


def load_matured_training(cur, first_dt, outcomes_through, horizon_days, offsets, split):
    frames = []
    for index, offset in enumerate(offsets, 1):
        cutoff = outcomes_through - timedelta(days=horizon_days + offset)
        if cutoff >= first_dt + timedelta(days=45):
            frame = fetch_snapshot(cur, cutoff, f"{split}_{index}", horizon_days)
            if not frame.empty:
                frames.append(frame)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def build_leak_free_datasets(
    cur, archive_end: date | None = None, *, include_refit: bool = True, horizon_days: int = 90,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, date | None]:
    """Build snapshots whose outcome windows end by the corresponding decision date."""
    first_dt, last_dt = cur.execute("SELECT MIN(visit_date), MAX(visit_date) FROM visits").fetchone()
    if not first_dt or not last_dt:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), last_dt
    if archive_end is not None and archive_end < last_dt:
        raise ValueError("Archive end precedes the latest visit in the database.")
    end = archive_end or last_dt
    valid_cutoff = end - timedelta(days=horizon_days)
    train = load_matured_training(cur, first_dt, valid_cutoff, horizon_days, (60, 30, 0), "train")
    valid = pd.DataFrame()
    if valid_cutoff >= first_dt + timedelta(days=60):
        valid = fetch_snapshot(cur, valid_cutoff, "valid", horizon_days)
    prod = pd.DataFrame()
    if include_refit:
        offsets = sorted({0, 30, 60, horizon_days, horizon_days + 30, horizon_days + 60}, reverse=True)
        prod = load_matured_training(cur, first_dt, end, horizon_days, offsets, "prod_train")
    return train, valid, prod, end


def has_validation_sample(train: pd.DataFrame, valid: pd.DataFrame, horizon_days: int = 90) -> bool:
    target = f"y_churn_{horizon_days}d"
    return (
        len(train) >= 40 and len(valid) >= 15
        and train[target].nunique() == 2 and valid[target].nunique() == 2
    )


def fit_churn_classifier(train: pd.DataFrame, horizon_days: int = 90):
    from catboost import CatBoostClassifier, Pool

    classifier = CatBoostClassifier(
        iterations=350, learning_rate=0.04, depth=4, l2_leaf_reg=6.0,
        eval_metric="Logloss", random_seed=42, thread_count=4, verbose=False, allow_writing_files=False,
    )
    classifier.fit(Pool(train[FEATURES], train[f"y_churn_{horizon_days}d"], cat_features=CAT_COLS))
    return classifier


def predict_churn(classifier, frame: pd.DataFrame) -> np.ndarray:
    from catboost import Pool

    return classifier.predict_proba(Pool(frame[FEATURES], cat_features=CAT_COLS), thread_count=4)[:, 1]


def fit_spend(train: pd.DataFrame):
    from catboost import CatBoostRegressor, Pool

    returning = train[train["y_future_spend_90d"] > 0]
    if len(returning) < 20 or returning["y_future_spend_90d"].nunique() < 2:
        return None
    reg = CatBoostRegressor(
        iterations=300, learning_rate=0.04, depth=4, l2_leaf_reg=8.0, loss_function="RMSE",
        random_seed=42, thread_count=4, verbose=False, allow_writing_files=False,
    )
    reg.fit(Pool(returning[SPEND_FEATURES], np.log1p(returning["y_future_spend_90d"]), cat_features=CAT_COLS))
    return reg


def load_calibration(cur, outcomes_through: date, *, fit_spend_correction: bool = False) -> dict:
    """Fit corrections from predictions known 90 days before the decision cutoff."""
    from catboost import Pool

    first = cur.execute("SELECT MIN(visit_date) FROM visits").fetchone()[0]
    cutoff = outcomes_through - timedelta(days=90)
    train = load_matured_training(cur, first, cutoff, 90, (60, 30, 0), "calibration_train")
    if len(train) < 40:
        return {}
    calibration = fetch_snapshot(cur, cutoff, "calibration")
    if not has_validation_sample(train, calibration):
        return {}
    train, calibration = map(add_peer_interval_ratio, (train, calibration))
    classifier = fit_churn_classifier(train)
    raw = classifier.predict(Pool(calibration[FEATURES], cat_features=CAT_COLS),
                             prediction_type="RawFormulaVal", thread_count=4)
    labels = calibration["y_churn_90d"]
    calibrator = LogisticRegression().fit(raw.reshape(-1, 1), labels)
    result = {"cutoff": str(cutoff), "patients": len(calibration)}
    slope = float(calibrator.coef_[0, 0])
    if slope > 0:
        result["platt"] = (slope, float(calibrator.intercept_[0]))
    returning = calibration[calibration["y_future_spend_90d"] > 0]
    if fit_spend_correction and len(returning) >= 15:
        reg = fit_spend(add_spend_features(train))
        if reg is not None:
            spend_calibration = add_spend_features(calibration).loc[returning.index]
            prediction = np.clip(reg.predict(spend_calibration[SPEND_FEATURES], thread_count=4), 0, 14)
            result["smearing"] = float(np.exp(np.log1p(returning["y_future_spend_90d"]) - prediction).mean())
    return result


def apply_platt(classifier, correction: dict) -> None:
    if "platt" in correction:
        slope, intercept = correction["platt"]
        scale, bias = classifier.get_scale_and_bias()
        classifier.set_scale_and_bias(scale * slope, bias * slope + intercept)


def validate_churn(tr_val: pd.DataFrame, va: pd.DataFrame, correction: dict | None = None) -> dict:
    classifier = fit_churn_classifier(tr_val)
    raw_risk = predict_churn(classifier, va)
    apply_platt(classifier, correction or {})
    metrics = churn_metrics(tr_val, va, predict_churn(classifier, va), 90)
    raw_metrics = churn_metrics(tr_val, va, raw_risk, 90)
    metrics["uncalibrated_brier"] = raw_metrics["catboost_brier_score"]
    metrics["uncalibrated_ece"] = raw_metrics["catboost_ece"]
    metrics["calibration_method"] = "platt_temporal" if correction and "platt" in correction else "insufficient_history"
    metrics["calibration_cutoff"] = correction.get("cutoff") if correction else None
    return metrics


def churn_metrics(tr_val, va, p_val, horizon_days):
    rec_val = va["recency_days_paid"].to_numpy(dtype=float)
    target = f"y_churn_{horizon_days}d"
    y_val = va[target].to_numpy(dtype=int)
    cutoff = va["cutoff_date"].iloc[0]

    calibration = []
    for lower, upper in ((0.0, 0.25), (0.25, 0.5), (0.5, 0.75), (0.75, 1.0)):
        selected = (p_val >= lower) & ((p_val <= upper) if upper == 1.0 else (p_val < upper))
        if not selected.any():
            continue
        calibration.append({
            "lower": lower, "upper": upper,
            "patients": int(selected.sum()),
            "without_paid_visit": int(y_val[selected].sum()),
            "mean_predicted_risk": round(float(p_val[selected].mean()), 4),
            "observed_rate": round(float(y_val[selected].mean()), 4),
        })
    baseline_risk = float(tr_val[target].mean())
    bins = np.minimum((p_val * 10).astype(int), 9)
    ece = sum(abs(p_val[bins == k].mean() - y_val[bins == k].mean()) * (bins == k).mean()
              for k in np.unique(bins))
    return {
        "validation_protocol": "strict_out_of_time_zero_overlap",
        "train_cutoffs": [str(day) for day in sorted(tr_val["cutoff_date"].unique())],
        "valid_cutoff": str(cutoff),
        "valid_window_end": str(cutoff + timedelta(days=horizon_days)),
        "train_rows": int(len(tr_val)),
        "valid_rows": int(len(va)),
        "valid_churn_rate": round(float(y_val.mean()), 4),
        "baseline_recency_roc_auc": round(float(roc_auc_score(y_val, rec_val)), 4),
        "baseline_recency_pr_auc": round(float(average_precision_score(y_val, rec_val)), 4),
        "catboost_roc_auc": round(float(roc_auc_score(y_val, p_val)), 4),
        "catboost_pr_auc": round(float(average_precision_score(y_val, p_val)), 4),
        "catboost_brier_score": round(float(brier_score_loss(y_val, p_val)), 4),
        "catboost_ece": round(float(ece), 4),
        "baseline_constant_brier_score": round(float(brier_score_loss(y_val, np.full(len(y_val), baseline_risk))), 4),
        "baseline_precision_at_50": round(precision_at_k(y_val, rec_val, 50), 4),
        "catboost_precision_at_50": round(precision_at_k(y_val, p_val, 50), 4),
        "baseline_precision_at_100": round(precision_at_k(y_val, rec_val, 100), 4),
        "catboost_precision_at_100": round(precision_at_k(y_val, p_val, 100), 4),
        "calibration_by_risk": calibration,
    }


def train_hurdle_models(
    val_train_df: pd.DataFrame, valid_df: pd.DataFrame, prod_train_df: pd.DataFrame,
    *, validation_correction: dict | None = None, production_correction: dict | None = None,
) -> dict | None:
    """Validate strictly out-of-time, then refit on all matured slices for production."""
    try:
        import catboost  # noqa: F401
    except ImportError:
        return None

    if not has_validation_sample(val_train_df, valid_df):
        return None

    tr_val = add_peer_interval_ratio(val_train_df)
    va = add_peer_interval_ratio(valid_df)

    validation_correction = validation_correction or {}
    production_correction = production_correction or {}
    metrics = validate_churn(tr_val, va, validation_correction)

    reg_val = fit_spend(add_spend_features(tr_val))
    va_spend = add_spend_features(va)
    va_ret = va_spend[va_spend["y_future_spend_90d"] > 0]
    if reg_val is not None and len(va_ret) >= 5:
        prediction = np.clip(reg_val.predict(va_ret[SPEND_FEATURES], thread_count=4), 0.0, 14.0)
        correction = validation_correction.get("smearing", 1)
        pred_log = np.maximum(0, prediction + np.log(correction))
        actual_log = np.log1p(va_ret["y_future_spend_90d"])
        median_log = np.full(len(va_ret), np.log1p(tr_val.loc[tr_val["y_future_spend_90d"] > 0, "y_future_spend_90d"]).median())
        metrics["spend_valid_rows"] = len(va_ret)
        metrics["spend_log_rmse"] = round(float(np.sqrt(mean_squared_error(actual_log, pred_log))), 4)
        metrics["baseline_spend_median_log_rmse"] = round(float(np.sqrt(mean_squared_error(actual_log, median_log))), 4)
        metrics["validation_smearing_factor"] = correction

    tr_prod = add_peer_interval_ratio(prod_train_df)
    clf_prod = fit_churn_classifier(tr_prod)
    apply_platt(clf_prod, production_correction)
    reg_prod = fit_spend(add_spend_features(tr_prod))
    metrics["production_smearing_factor"] = production_correction.get("smearing", 1)
    metrics["production_calibration_cutoff"] = production_correction.get("cutoff")

    return {"clf": clf_prod, "reg": reg_prod, "metrics": metrics}


def constrain_risk(horizon_days: int, probabilities: np.ndarray, risk_90d: np.ndarray) -> np.ndarray:
    if horizon_days == 30:
        return np.maximum(probabilities, risk_90d)
    if horizon_days == 180:
        return np.minimum(probabilities, risk_90d)
    raise ValueError(f"Unsupported additional horizon: {horizon_days}")


def train_additional_horizons(cur, archive_end: date, *, include_refit: bool = True):
    reports = {}
    models = {}
    try:
        import catboost  # noqa: F401
    except ImportError:
        return models, {str(days): {"status": "catboost_unavailable"} for days in EXTRA_HORIZONS}
    first_dt = cur.execute("SELECT MIN(visit_date) FROM visits").fetchone()[0]
    for horizon in EXTRA_HORIZONS:
        train, valid, refit, _ = build_leak_free_datasets(
            cur, archive_end, include_refit=include_refit, horizon_days=horizon,
        )
        if not has_validation_sample(train, valid, horizon):
            reports[str(horizon)] = {"status": "insufficient_history"}
            continue
        train = add_peer_interval_ratio(train)
        valid = add_peer_interval_ratio(valid)
        raw_risk = predict_churn(fit_churn_classifier(train, horizon), valid)
        report = {"status": "validated", "raw": churn_metrics(train, valid, raw_risk, horizon)}

        cutoff = valid["cutoff_date"].iloc[0]
        anchor_train = load_matured_training(cur, first_dt, cutoff, 90, (60, 30, 0), "anchor")
        if len(anchor_train) >= 40 and anchor_train["y_churn_90d"].nunique() == 2:
            anchor = fit_churn_classifier(add_peer_interval_ratio(anchor_train))
            apply_platt(anchor, load_calibration(cur, cutoff))
            anchor_risk = predict_churn(anchor, valid)
            published_risk = constrain_risk(horizon, raw_risk, anchor_risk)
            report["published"] = churn_metrics(train, valid, published_risk, horizon)
            report["adjusted_patients"] = int(np.count_nonzero(raw_risk != published_risk))
        reports[str(horizon)] = report
        if include_refit:
            models[horizon] = fit_churn_classifier(add_peer_interval_ratio(refit), horizon)
    return models, reports


def write_metrics(out_dir: Path, metrics: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out_dir) as folder:
        temp = Path(folder) / "metrics.json"
        temp.write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(out_dir / "metrics.json")


def main() -> None:
    from ..db import connect

    parser = argparse.ArgumentParser(description="Train or validate CatBoost risks at 30, 90 and 180 days.")
    parser.add_argument("--demo", action="store_true", help="Use fictional visits in temporary PostgreSQL tables.")
    parser.add_argument("--validate-only", action="store_true", help="Save only aggregate holdout metrics.")
    parser.add_argument("--archive-end", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="Confirmed last day covered by the export, for validation only.")
    parser.add_argument("--output", type=Path, help="Directory for the CatBoost files and metrics.")
    args = parser.parse_args()
    if args.archive_end is not None and (not args.validate_only or args.demo):
        parser.error("--archive-end requires --validate-only and a local archive.")

    subdir = "validation-demo" if args.demo else "validation"
    if not args.validate_only:
        subdir = "demo" if args.demo else "trained"
    out_dir = args.output if args.output is not None else (ML_ARTIFACTS_DIR / subdir if args.demo or args.validate_only else ML_ARTIFACTS_DIR)

    with connect() as db, db.cursor() as cur:
        if args.validate_only and not args.demo:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db_mode = source_mode(cur)
        source = {"data_source": db_mode if db_mode != "empty" else "demo"}
        if not args.demo and not args.validate_only:
            use_real_history(cur)
        if args.demo:
            from .demo_data import load_demo

            source = {**load_demo(cur), "data_source": "demo"}

        first, latest, visits, patients = cur.execute(
            "SELECT MIN(visit_date), MAX(visit_date), COUNT(*), COUNT(DISTINCT patient_id) FROM visits"
        ).fetchone()
        if args.archive_end is not None and latest is not None and args.archive_end < latest:
            parser.error("--archive-end must be on or after the latest imported visit.")
        val_train, valid, prod_train, last_dt = build_leak_free_datasets(
            cur, args.archive_end, include_refit=not args.validate_only,
        )
        if args.validate_only and not args.demo:
            demo_visits = cur.execute(
                "SELECT count(*) FROM visits WHERE source_filename LIKE 'demo-visit-%'"
            ).fetchone()[0]
            if demo_visits == visits and visits:
                source["data_source"] = "demo"
            elif demo_visits:
                parser.error("Demo visits are mixed with imported records. Validate in a separate database.")
        classifiers, horizons = train_additional_horizons(
            cur, last_dt, include_refit=not args.validate_only,
        ) if last_dt else ({}, {})
        validation_correction = load_calibration(
            cur, last_dt - timedelta(days=90), fit_spend_correction=not args.validate_only,
        ) if last_dt and has_validation_sample(val_train, valid) else {}
        production_correction = load_calibration(cur, last_dt, fit_spend_correction=True) if last_dt and not args.validate_only else {}

    coverage = {
        "archive_start": str(first) if first else None,
        "latest_visit_date": str(latest) if latest else None,
        "archive_end": str(last_dt) if last_dt else None,
        "archive_end_basis": "confirmed_export_coverage" if args.archive_end else "latest_imported_visit",
        "archive_visits": visits,
        "archive_patients": patients,
    }
    from catboost import __version__ as catboost_version

    if args.validate_only:
        if not has_validation_sample(val_train, valid):
            parser.exit(1, "Insufficient dated history with both outcomes in training and validation.\n")
        metrics = {
            **source, **coverage, "catboost_version": catboost_version, "horizons": horizons,
            **validate_churn(add_peer_interval_ratio(val_train), add_peer_interval_ratio(valid), validation_correction),
        }
        write_metrics(out_dir, publish_metadata(metrics, source["data_source"], patients, visits))
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
        return

    bundle = train_hurdle_models(val_train, valid, prod_train, validation_correction=validation_correction,
                                 production_correction=production_correction)
    if bundle is None:
        parser.exit(1, "CatBoost training requires dependencies and sufficient dated history with both classes.\n")

    out_dir.mkdir(parents=True, exist_ok=True)
    metrics = {
        **source, **coverage, **bundle["metrics"],
        "horizons": horizons,
        "catboost_version": catboost_version,
        "production_fit_rows": len(prod_train),
        "production_fit_cutoffs": [str(day) for day in sorted(prod_train["cutoff_date"].unique())],
        "features": FEATURES,
        "spend_features": SPEND_FEATURES,
        "classifier_file": "churn_90d.cbm",
        "additional_classifier_files": {str(days): f"churn_{days}d.cbm" for days in classifiers},
        "regressor_file": "spend_90d.cbm" if bundle["reg"] is not None else None,
    }
    model_files = [(bundle["clf"], metrics["classifier_file"]), (bundle["reg"], metrics["regressor_file"])]
    model_files.extend((model, f"churn_{days}d.cbm") for days, model in classifiers.items())
    with TemporaryDirectory(dir=out_dir) as folder:
        for model, filename in model_files:
            if filename is not None:
                temp = Path(folder) / filename
                model.save_model(str(temp))
                temp.replace(out_dir / filename)
    if bundle["reg"] is None:
        (out_dir / "spend_90d.cbm").unlink(missing_ok=True)
    for days in set(EXTRA_HORIZONS) - classifiers.keys():
        (out_dir / f"churn_{days}d.cbm").unlink(missing_ok=True)
    metrics = publish_metadata(metrics, source["data_source"], patients, visits)
    if not args.demo and args.output is None:
        from ..orchestrator import recalculate_all_now

        report = recalculate_all_now(trained_bundle={**bundle, "metrics": metrics, "classifiers": classifiers})
        metrics = report["ml"]["metrics"]
    else:
        write_metrics(out_dir, metrics)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
