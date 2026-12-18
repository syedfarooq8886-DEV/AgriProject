"""Training and evaluation for the market-price forecasting model."""

from datetime import datetime, timezone
import os

import numpy as np
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error
from sklearn.model_selection import TimeSeriesSplit

from ml_models.data_pipeline import (
    MIN_OBSERVATIONS,
    observations_fingerprint,
    prepare_observations,
    training_matrix,
)


MODEL_VERSION = 2


def fit_model_bundle(observations):
    dates, values = prepare_observations(observations)
    min_points = int(os.getenv("MIN_TRAIN_POINTS", "40"))
    if len(dates) < min_points:
        raise ValueError(
            "Insufficient data: at least " + str(min_points) + " daily points required."
        )

    features, targets = training_matrix(dates, values)
    if len(targets) < 13:
        raise ValueError(
            "Not enough usable training samples after the 14-day feature warm-up."
        )

    if len(targets) < 12:
        raise ValueError("Insufficient data: not enough usable lagged training samples.")

    tscv = TimeSeriesSplit(n_splits=3)
    model_predictions = []
    actuals = []
    last_baseline_predictions = []
    ma7_baseline_predictions = []
    for train_index, test_index in tscv.split(features):
        if len(train_index) < 4:
            continue
        validation_model = RandomForestRegressor(
            n_estimators=200, min_samples_leaf=2, random_state=17, n_jobs=1
        )
        validation_model.fit(features[train_index], targets[train_index])
        model_predictions.extend(validation_model.predict(features[test_index]).tolist())
        actuals.extend(targets[test_index].tolist())
        last_baseline_predictions.extend(features[test_index, 0].tolist())
        ma7_baseline_predictions.extend(features[test_index, 6].tolist())

    validation_actuals = np.asarray(actuals, dtype=float)
    validation_predictions = np.asarray(model_predictions, dtype=float)
    last_predictions = np.asarray(last_baseline_predictions, dtype=float)
    ma7_predictions = np.asarray(ma7_baseline_predictions, dtype=float)
    if not len(validation_actuals):
        raise ValueError("Insufficient data for 3 time-ordered validation splits.")
    residuals = validation_actuals - validation_predictions
    absolute_errors = np.abs(residuals)
    mae = float(mean_absolute_error(validation_actuals, validation_predictions))
    rmse = float(np.sqrt(mean_squared_error(validation_actuals, validation_predictions)))
    mape = float(np.mean(np.abs(residuals / np.maximum(validation_actuals, 0.01))) * 100)
    direction_actual = np.sign(validation_actuals[1:] - validation_actuals[:-1])
    direction_predicted = np.sign(validation_predictions[1:] - validation_predictions[:-1])
    directional_accuracy = float(
        np.mean(direction_actual == direction_predicted) * 100
        if len(direction_actual) else 0.0
    )
    last_mae = float(mean_absolute_error(validation_actuals, last_predictions))
    ma7_mae = float(mean_absolute_error(validation_actuals, ma7_predictions))
    baseline_mae = min(last_mae, ma7_mae)
    baseline_name = "Last price" if last_mae <= ma7_mae else "7-day moving average"

    model = RandomForestRegressor(
        n_estimators=200,
        min_samples_leaf=2,
        random_state=17,
        n_jobs=1,
    )
    model.fit(features, targets)
    metrics = {
        "mae": mae,
        "rmse": rmse,
        "mape": mape,
        "directional_accuracy": directional_accuracy,
        "baseline_mae": baseline_mae,
        "baseline_name": baseline_name,
        "beats_baseline": mae < baseline_mae,
        "validation_samples": int(len(validation_actuals)),
        "training_samples": int(len(features) - len(validation_actuals)),
        "observations": int(len(dates)),
        "first_observation": dates[0].isoformat(),
        "last_observation": dates[-1].isoformat(),
        "validation_method": "TimeSeriesSplit with 3 splits (chronological, no shuffle)",
    }
    return {
        "model_version": MODEL_VERSION,
        "model": model,
        "metrics": metrics,
        "validation_residuals": [float(error) for error in absolute_errors],
        "fingerprint": observations_fingerprint(dates, values),
        "dates": dates,
        "values": values,
        "trained_at": datetime.now(timezone.utc).isoformat(),
    }
