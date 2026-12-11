from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, precision_score, recall_score
from xgboost import XGBClassifier

FEATURES = [
    "rain_1h_mm",
    "rain_24h_mm",
    "rain_48h_mm",
    "soil_moisture_pct",
    "soil_moisture_delta_3h",
    "inclinometer_tilt_deg",
    "pore_pressure_kpa",
    "slope_deg",
    "geology_fragility",
    "ndvi_index",
    "road_cut_factor",
]

def make_synthetic_dataset(n: int = 12000, seed: int = 42):
    """Generate reproducible demo data; these labels are not observed landslide events."""
    rng = np.random.default_rng(seed)

    rain_24h = rng.exponential(scale=38.0, size=n).clip(0, 320)
    rain_48h = (rain_24h * rng.uniform(1.1, 1.8, size=n)).clip(0, 480)
    rain_1h = (rain_24h * rng.uniform(0.05, 0.35, size=n)).clip(0, 95)

    slope_deg = rng.uniform(22, 55, size=n)
    geology_fragility = rng.uniform(0.35, 0.96, size=n)
    ndvi_index = rng.uniform(0.20, 0.88, size=n)
    road_cut_factor = rng.uniform(0.20, 0.96, size=n)

    soil_moisture = np.clip(
        22.0 + 0.22 * rain_24h + 0.12 * rain_48h + rng.normal(0, 6.0, size=n),
        12.0,
        98.0,
    )
    soil_delta_3h = np.clip(
        (rain_1h * 0.25) + rng.normal(0.5, 2.0, size=n), -5.0, 28.0
    )
    tilt_deg = np.clip(
        0.15 + 0.006 * rain_24h + 0.015 * np.maximum(0, soil_moisture - 65) + rng.normal(0, 0.25, size=n),
        0.0,
        6.0,
    )
    pore_pressure = np.clip(
        0.098 * 9.81 * (soil_moisture / 20.0) + 0.04 * rain_24h + rng.normal(0, 2.5, size=n),
        2.0,
        85.0,
    )

    # Physical instability index (higher when steep + fragile + saturated + tilting + low vegetation)
    instability = (
        0.016 * rain_24h
        + 0.008 * rain_48h
        + 0.045 * np.maximum(0, soil_moisture - 55)
        + 0.85 * tilt_deg
        + 0.05 * np.maximum(0, slope_deg - 32)
        + 2.2 * geology_fragility
        + 1.5 * road_cut_factor
        - 1.8 * ndvi_index
        - 6.2
    )
    prob = 1.0 / (1.0 + np.exp(-instability))
    y = (rng.random(size=n) < prob).astype(int)

    df = pd.DataFrame({
        "rain_1h_mm": rain_1h,
        "rain_24h_mm": rain_24h,
        "rain_48h_mm": rain_48h,
        "soil_moisture_pct": soil_moisture,
        "soil_moisture_delta_3h": soil_delta_3h,
        "inclinometer_tilt_deg": tilt_deg,
        "pore_pressure_kpa": pore_pressure,
        "slope_deg": slope_deg,
        "geology_fragility": geology_fragility,
        "ndvi_index": ndvi_index,
        "road_cut_factor": road_cut_factor,
    })

    return df, y


def evaluate_synthetic_holdout(model, n: int = 1200, seed: int = 2027):
    """Measure reproducibility on synthetic holdout data, never as field validation."""
    features, labels = make_synthetic_dataset(n=n, seed=seed)
    probabilities = model.predict_proba(features[FEATURES])[:, 1]
    predicted = (probabilities >= 0.5).astype(int)
    return {
        "precision": float(precision_score(labels, predicted, zero_division=0)),
        "recall": float(recall_score(labels, predicted, zero_division=0)),
        "pr_auc": float(average_precision_score(labels, probabilities)),
        "sample_count": int(n),
        "positive_count": int(labels.sum()),
    }


def train_and_save():
    df, y = make_synthetic_dataset(n=12000, seed=42)
    model = XGBClassifier(
        n_estimators=180,
        max_depth=5,
        learning_rate=0.06,
        subsample=0.85,
        colsample_bytree=0.85,
        eval_metric="logloss",
        random_state=42,
    )
    model.fit(df, y)

    out_path = Path(__file__).resolve().parents[2] / "data" / "model.joblib"
    joblib.dump({"model": model, "features": FEATURES}, out_path)
    print(f"Model saved to {out_path} (positive rate: {y.mean():.2%})")

if __name__ == "__main__":
    train_and_save()

