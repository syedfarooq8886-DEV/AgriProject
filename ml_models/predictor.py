"""Forecasting interface and persistence for crop market-price models."""

import hashlib
import json
import math
import os
import tempfile
from datetime import timedelta

import joblib
import numpy as np

from ml_models.data_pipeline import (
    MIN_OBSERVATIONS,
    build_features,
    observations_fingerprint,
    prepare_observations,
)
from ml_models.train_model import MODEL_VERSION, fit_model_bundle


class InsufficientData(ValueError):
    """Raised when a time series is too short for a meaningful forecast."""


def _scope_key(scope):
    normalized = {
        key: (str(value).strip().casefold() if value else "")
        for key, value in sorted((scope or {}).items())
    }
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20], normalized


def _model_paths(scope, model_dir):
    key, normalized_scope = _scope_key(scope)
    directory = model_dir or os.path.dirname(__file__)
    os.makedirs(directory, exist_ok=True)
    return (
        os.path.join(directory, "price_model_" + key + ".joblib"),
        os.path.join(directory, "metrics.json"),
        key,
        normalized_scope,
    )


def _atomic_write(path, writer):
    directory = os.path.dirname(path)
    descriptor, temporary_path = tempfile.mkstemp(dir=directory)
    os.close(descriptor)
    try:
        writer(temporary_path)
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def save_model_bundle(bundle, scope=None, model_dir=None):
    model_path, metrics_path, key, normalized_scope = _model_paths(scope, model_dir)
    _atomic_write(model_path, lambda path: joblib.dump(bundle, path))

    metrics_document = {"model_version": MODEL_VERSION, "models": {}}
    if os.path.isfile(metrics_path):
        with open(metrics_path, "r", encoding="utf-8") as metrics_file:
            metrics_document = json.load(metrics_file)
    metrics_document["model_version"] = MODEL_VERSION
    metrics_document.setdefault("models", {})[key] = {
        "scope": normalized_scope,
        "fingerprint": bundle["fingerprint"],
        "trained_at": bundle["trained_at"],
        **bundle["metrics"],
    }
    _atomic_write(
        metrics_path,
        lambda path: _write_json(path, metrics_document),
    )
    return model_path


def _write_json(path, value):
    with open(path, "w", encoding="utf-8") as output:
        json.dump(value, output, indent=2, sort_keys=True)


def _load_or_train_bundle(observations, dates, values, scope, model_dir):
    model_path, _, _, _ = _model_paths(scope, model_dir)
    fingerprint = observations_fingerprint(dates, values)
    if os.path.isfile(model_path):
        bundle = joblib.load(model_path)
        if (
            bundle.get("model_version") == MODEL_VERSION
            and bundle.get("fingerprint") == fingerprint
        ):
            return bundle
    bundle = fit_model_bundle(observations)
    save_model_bundle(bundle, scope, model_dir)
    return bundle


def predict_price(
    observations, days=7, scope=None, model_dir=None, persist_model=True
):
    if days not in (7, 15, 30):
        raise ValueError("Forecast period must be 7, 15 or 30 days.")
    dates, values = prepare_observations(observations)
    min_points = int(os.getenv("MIN_TRAIN_POINTS", "40"))
    if len(dates) < min_points:
        raise InsufficientData("Insufficient data")
    if days == 30 or len(dates) < max(min_points, 3 * days):
        if days == 30:
            raise InsufficientData("30-day forecast needs more data")
        raise InsufficientData(str(days) + "-day forecast needs more data")

    normalized_observations = list(zip(dates, values))
    if persist_model:
        bundle = _load_or_train_bundle(
            normalized_observations, dates, values, scope, model_dir
        )
    else:
        bundle = fit_model_bundle(normalized_observations)
    history_dates = list(dates)
    history_values = list(values)
    forecast, forecast_dates = [], []
    for _ in range(days):
        target_date = history_dates[-1] + timedelta(days=1)
        features = build_features(history_dates, history_values, target_date)
        prediction = max(0.01, float(bundle["model"].predict([features])[0]))
        history_dates.append(target_date)
        history_values.append(prediction)
        forecast.append(prediction)
        forecast_dates.append(target_date.isoformat())

    current_price = float(values[-1])
    predicted_price = float(forecast[-1])
    change = predicted_price - current_price
    residuals = np.asarray(bundle["validation_residuals"], dtype=float)
    base_error = float(np.quantile(np.abs(residuals), 0.9))
    interval_width = base_error * math.sqrt(days)
    history_span = (dates[-1] - dates[0]).days
    confidence_label = "Low" if history_span < 90 else (
        "High" if bundle["metrics"].get("beats_baseline") else "Medium"
    )
    if history_span < 90:
        confidence_label = "Low" if confidence_label == "Low" else "Medium"
    beats_baseline = bool(bundle["metrics"].get("beats_baseline"))
    if not beats_baseline:
        baseline_name = bundle["metrics"].get("baseline_name", "Last price")
        baseline_history = list(values)
        forecast = []
        for _ in range(days):
            if baseline_name == "7-day moving average":
                baseline_price = float(np.mean(baseline_history[-7:]))
            else:
                baseline_price = current_price
            forecast.append(baseline_price)
            baseline_history.append(baseline_price)
        predicted_price = float(forecast[-1])
        change = predicted_price - current_price
        trend_message = "rising" if change > 0 else "falling" if change < 0 else "stable"
    else:
        trend_message = "rise" if change > 0 else "fall" if change < 0 else "remain stable"
    return {
        "current_price": current_price,
        "predicted_price": predicted_price,
        "change": change,
        "change_pct": change / current_price * 100,
        "trend": trend_message,
        "days": days,
        "mae": bundle["metrics"]["mae"],
        "rmse": bundle["metrics"]["rmse"],
        "mape": bundle["metrics"].get("mape", 0.0),
        "directional_accuracy": bundle["metrics"].get("directional_accuracy", 0.0),
        "baseline_mae": bundle["metrics"]["baseline_mae"],
        "baseline_name": bundle["metrics"].get("baseline_name", "naive baseline"),
        "estimate_source": "model" if beats_baseline else "baseline",
        "beats_baseline": beats_baseline,
        "validation_samples": bundle["metrics"]["validation_samples"],
        "confidence_level": 90,
        "confidence_label": confidence_label,
        "confidence_lower": max(0.01, predicted_price - interval_width) if beats_baseline else None,
        "confidence_upper": predicted_price + interval_width if beats_baseline else None,
        "confidence_range_method": (
            "Indicative range: 90th-percentile absolute one-step holdout error "
            "scaled by the square root of the forecast horizon; not calibrated."
        ),
        "points": len(dates),
        "coverage_start": dates[0].isoformat(),
        "coverage_end": dates[-1].isoformat(),
        "history_span_days": history_span,
        "coverage_banner": "Based on " + str(len(dates)) + " days of data (from " + dates[0].isoformat() + " to " + dates[-1].isoformat() + "). Short history; treat as a rough estimate.",
        "scope": "All-market crop average",
        "history": values.tolist(),
        "history_dates": [observed_date.isoformat() for observed_date in dates],
        "forecast": forecast,
        "forecast_dates": forecast_dates,
    }
