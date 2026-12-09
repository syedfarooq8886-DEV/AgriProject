from datetime import date

import numpy as np
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error


class InsufficientData(ValueError):
    """Raised when a time series is too short for a meaningful forecast."""


def predict_price(observations, days=7):
    if days not in (7, 15, 30):
        raise ValueError("Forecast period must be 7, 15 or 30 days.")
    rows = sorted(observations, key=lambda x: x[0])
    if len(rows) < 30:
        raise InsufficientData("Not enough verified market data for a forecast (at least 30 daily points required).")
    values = np.asarray([float(row[1]) for row in rows], dtype=float)
    if not np.isfinite(values).all() or np.any(values <= 0):
        raise ValueError("Price history contains invalid values.")
    def features(i):
        return [values[i - lag] for lag in (1, 2, 3, 7, 14) if i >= lag] + [
            np.sin(2 * np.pi * i / 365.25), np.cos(2 * np.pi * i / 365.25), i % 7]
    start = 14
    xs = np.asarray([features(i) for i in range(start, len(values))])
    ys = values[start:]
    split = max(1, int(len(xs) * .8))
    model = RandomForestRegressor(n_estimators=100, random_state=17, min_samples_leaf=2)
    model.fit(xs[:split], ys[:split])
    mae = float(mean_absolute_error(ys[split:], model.predict(xs[split:]))) if split < len(xs) else 0.0
    history = list(values)
    for offset in range(days):
        i = len(history)
        row = [history[i - lag] for lag in (1, 2, 3, 7, 14)]
        row += [np.sin(2 * np.pi * i / 365.25), np.cos(2 * np.pi * i / 365.25), i % 7]
        history.append(max(0.01, float(model.predict(np.asarray([row]))[0])))
    current = float(values[-1])
    predicted = float(np.mean(history[-days:]))
    return {"current_price": current, "predicted_price": predicted,
            "change": predicted - current, "change_pct": (predicted - current) / current * 100,
            "days": days, "mae": mae, "points": len(values),
            "history": values.tolist(), "forecast": history[len(values):]}
