"""Preparation and feature construction for market-price time series."""

from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
import hashlib
import json
import math
import os

import numpy as np


MIN_OBSERVATIONS = int(os.getenv("MIN_TRAIN_POINTS", "40"))
FEATURE_NAMES = (
    "last_price", "price_1d_ago", "price_2d_ago", "price_3d_ago",
    "price_7d_ago", "price_14d_ago", "mean_7d", "mean_14d",
    "std_7d", "std_14d", "momentum", "day_of_week",
)


def prepare_observations(observations):
    """Validate observations and average multiple prices recorded on one date."""
    daily_prices = {}
    for observed_date, price in observations:
        if isinstance(observed_date, datetime):
            observed_date = observed_date.date()
        elif not isinstance(observed_date, date):
            observed_date = date.fromisoformat(str(observed_date))
        value = float(price)
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Price history contains invalid values.")
        daily_prices.setdefault(observed_date, []).append(value)

    dates = sorted(daily_prices)
    values = np.asarray(
        [float(np.mean(daily_prices[day])) for day in dates], dtype=float
    )
    return dates, values


def build_features(history_dates, history_values, target_date):
    """Build features using only observations strictly before target_date."""
    end = bisect_right(history_dates, target_date - timedelta(days=1))
    dates = history_dates[:end]
    values = history_values[:end]
    if not dates:
        raise ValueError("At least one prior price observation is required.")

    def price_at_or_before(day):
        index = bisect_right(dates, day) - 1
        return float(values[max(index, 0)])

    def window_values(days):
        cutoff = target_date - timedelta(days=days)
        start = bisect_left(dates, cutoff)
        window = values[start:]
        return window if len(window) else values[-1:]

    recent_7 = window_values(7)
    recent_14 = window_values(14)
    momentum = float(values[-1] - values[-7]) if len(values) >= 7 else 0.0
    return np.asarray(
        [
            float(values[-1]),
            price_at_or_before(target_date - timedelta(days=1)),
            price_at_or_before(target_date - timedelta(days=2)),
            price_at_or_before(target_date - timedelta(days=3)),
            price_at_or_before(target_date - timedelta(days=7)),
            price_at_or_before(target_date - timedelta(days=14)),
            float(np.mean(recent_7)),
            float(np.mean(recent_14)),
            float(np.std(recent_7)),
            float(np.std(recent_14)),
            momentum,
            float(target_date.weekday()),
        ],
        dtype=float,
    )


def training_matrix(dates, values):
    """Create one-step-ahead samples with strictly historical input features."""
    features, targets = [], []
    for index in range(1, len(dates)):
        if (dates[index] - dates[0]).days < 14:
            continue
        features.append(build_features(dates[:index], values[:index], dates[index]))
        targets.append(float(values[index]))
    return np.asarray(features, dtype=float), np.asarray(targets, dtype=float)


def observations_fingerprint(dates, values):
    payload = [
        [observed_date.isoformat(), format(float(price), ".12g")]
        for observed_date, price in zip(dates, values)
    ]
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
