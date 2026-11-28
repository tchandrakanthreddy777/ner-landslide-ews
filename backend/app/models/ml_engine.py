from pathlib import Path
import joblib
import numpy as np
import pandas as pd
import shap

from app.models.train_model import train_and_save


MODEL_PATH = Path(__file__).resolve().parents[2] / "data" / "model.joblib"

FRIENDLY_NAMES = {
    "rain_1h_mm": "1h Rainfall Intensity",
    "rain_24h_mm": "24h Cumulative Rain",
    "rain_48h_mm": "48h Antecedent Rain",
    "soil_moisture_pct": "Subsurface Soil Moisture",
    "soil_moisture_delta_3h": "3h Moisture Surge",
    "inclinometer_tilt_deg": "Ground Tilt / Creep",
    "pore_pressure_kpa": "Pore Water Pressure",
    "slope_deg": "Terrain Slope Angle",
    "geology_fragility": "Rock/Soil Fragility",
    "ndvi_index": "Vegetation Cover (NDVI)",
    "road_cut_factor": "Road-Cut Exposure",
}

class LandslideRiskEngine:
    def __init__(self):
        if not MODEL_PATH.exists():
            train_and_save()
        bundle = joblib.load(MODEL_PATH)
        self.model = bundle["model"]
        self.features = bundle["features"]
        self.explainer = shap.TreeExplainer(self.model)

    def check_sensor_health(self, reading: dict) -> dict:
        flags = []
        sm = reading.get("soil_moisture_pct", 0)
        tilt = reading.get("inclinometer_tilt_deg", 0)
        rain_24 = reading.get("rain_24h_mm", 0)
        delta_sm = reading.get("soil_moisture_delta_3h", 0)

        if sm < 0 or sm > 100:
            flags.append("OUT_OF_RANGE_SOIL_MOISTURE")
        if delta_sm > 18 and rain_24 < 5:
            flags.append("SENSOR_DRIFT_SUSPECT_DRY_SPIKE")
        if tilt < 0 or tilt > 15:
            flags.append("INCLINOMETER_ANOMALY")

        return {
            "healthy": len(flags) == 0,
            "status": "OK" if len(flags) == 0 else "DRIFT_SUSPECT",
            "flags": flags,
        }

    def score(self, payload: dict) -> dict:
        health = self.check_sensor_health(payload)
        row = {col: float(payload.get(col, 0.0)) for col in self.features}

        # If sensor drift is suspected without rain, dampen the anomalous moisture jump
        if not health["healthy"] and "SENSOR_DRIFT_SUSPECT_DRY_SPIKE" in health["flags"]:
            row["soil_moisture_delta_3h"] = min(row["soil_moisture_delta_3h"], 1.5)

        df = pd.DataFrame([row])[self.features]
        prob = float(self.model.predict_proba(df)[0][1])
        score_0_100 = int(round(np.clip(prob * 100.0, 0, 100)))

        shap_vals = self.explainer.shap_values(df)
        if isinstance(shap_vals, list):
            vals = shap_vals[1][0]
        else:
            vals = shap_vals[0]

        contributions = []
        for feat, val in zip(self.features, vals):
            contributions.append({
                "feature": feat,
                "label": FRIENDLY_NAMES.get(feat, feat),
                "impact": round(float(val) * 18.0, 1),
            })

        contributions.sort(key=lambda x: abs(x["impact"]), reverse=True)

        if score_0_100 >= 80:
            tier = "CRITICAL"
            road_status = "BLOCKED / EVACUATE"
        elif score_0_100 >= 55:
            tier = "HIGH"
            road_status = "RESTRICTED (HEAVY VEHICLES HALTED)"
        elif score_0_100 >= 30:
            tier = "MODERATE"
            road_status = "CAUTION / WATCH"
        else:
            tier = "LOW"
            road_status = "OPEN"

        confidence = 0.92 if health["healthy"] else 0.64

        return {
            "risk_score": score_0_100,
            "tier": tier,
            "road_status": road_status,
            "confidence": confidence,
            "sensor_health": health,
            "top_drivers": contributions[:4],
        }