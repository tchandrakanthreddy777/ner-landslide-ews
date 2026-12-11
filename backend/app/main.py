from datetime import datetime, timezone
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from uuid import uuid4

import httpx
import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sklearn.metrics import average_precision_score, precision_score, recall_score

app = FastAPI(title="NER Landslide Early Warning System API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AlertTriggerPayload(BaseModel):
    zone_id: str = Field(..., min_length=1)
    risk_level: str = Field(default="CRITICAL")
    district: Optional[str] = None
    state: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    message: Optional[str] = None


class AlertActionPayload(BaseModel):
    action: str = Field(default="ACKNOWLEDGE")
    notes: Optional[str] = None


class ReportReviewPayload(BaseModel):
    status: Literal["VERIFIED", "REJECTED"]
    notes: Optional[str] = None


class ModelPredictionPayload(BaseModel):
    features: Dict[str, float]
    is_test: bool = True


class TelemetryPayload(BaseModel):
    zone_id: str = Field(..., min_length=1)
    # Accept both the dashboard's compact fields and simulator/model feature names.
    rainfall_mm: Optional[float] = Field(default=None, ge=0, le=2000)
    soil_moisture: Optional[float] = Field(default=None, ge=0, le=1)
    tilt_deg: Optional[float] = Field(default=None, ge=0, le=90)
    pore_pressure_kpa: Optional[float] = Field(default=None, ge=0, le=10000)
    rain_1h_mm: Optional[float] = Field(default=None, ge=0, le=1000)
    rain_24h_mm: Optional[float] = Field(default=None, ge=0, le=2000)
    rain_48h_mm: Optional[float] = Field(default=None, ge=0, le=4000)
    soil_moisture_pct: Optional[float] = Field(default=None, ge=0, le=100)
    soil_moisture_delta_3h: Optional[float] = Field(default=None, ge=-100, le=100)
    inclinometer_tilt_deg: Optional[float] = Field(default=None, ge=0, le=90)
    is_test: bool = False


class SimulatePayload(BaseModel):
    zone_id: str
    rainfall_multiplier: float = 1.5
    risk_level: Optional[str] = None


ZONES_DB: List[Dict[str, Any]] = [
    {
        "zone_id": "NER-ML-01",
        "name": "East Khasi Hills Escarpment",
        "district": "East Khasi Hills",
        "state": "Meghalaya",
        "lat": 25.5788,
        "lon": 91.8933,
        "risk_level": "HIGH",
        "rainfall_mm": 84.5,
        "soil_moisture": 0.78,
    },
    {
        "zone_id": "NER-SK-01",
        "name": "Gangtok Slope Sector",
        "district": "Gangtok",
        "state": "Sikkim",
        "lat": 27.3389,
        "lon": 88.6065,
        "risk_level": "MODERATE",
        "rainfall_mm": 52.0,
        "soil_moisture": 0.64,
    },
    {
        "zone_id": "NER-AS-01",
        "name": "Haflong Hill Corridor",
        "district": "Dima Hasao",
        "state": "Assam",
        "lat": 25.1700,
        "lon": 93.0175,
        "risk_level": "MODERATE",
        "rainfall_mm": 46.2,
        "soil_moisture": 0.61,
    },
    {
        "zone_id": "NER-AR-01",
        "name": "Tawang Mountain Pass",
        "district": "Tawang",
        "state": "Arunachal Pradesh",
        "lat": 27.5861,
        "lon": 91.8594,
        "risk_level": "LOW",
        "rainfall_mm": 28.4,
        "soil_moisture": 0.52,
    },
]

ALERTS_DB: List[Dict[str, Any]] = []
REPORTS_DB: List[Dict[str, Any]] = []
REPORT_PHOTOS_DB: Dict[str, Dict[str, Any]] = {}
# Recent telemetry history for replay; in-memory until persistent storage is configured.
TELEMETRY_HISTORY_DB: List[Dict[str, Any]] = []
MODEL_FEATURES = [
    "rain_1h_mm", "rain_24h_mm", "rain_48h_mm", "soil_moisture_pct",
    "soil_moisture_delta_3h", "inclinometer_tilt_deg", "pore_pressure_kpa",
    "slope_deg", "geology_fragility", "ndvi_index", "road_cut_factor",
]
MAX_REPORT_PHOTO_BYTES = 5 * 1024 * 1024
MAX_EVALUATION_CSV_BYTES = 5 * 1024 * 1024


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _find_zone(zone_id: str) -> Optional[Dict[str, Any]]:
    for zone in ZONES_DB:
        if zone["zone_id"].upper() == zone_id.strip().upper():
            return zone
    return None


@lru_cache(maxsize=1)
def _get_risk_engine():
    from .models.ml_engine import LandslideRiskEngine

    return LandslideRiskEngine()


def _create_alert(
    zone_id: str,
    risk_level: str = "CRITICAL",
    district: Optional[str] = None,
    state: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    message: Optional[str] = None,
    is_test: bool = False,
) -> Dict[str, Any]:
    zone = _find_zone(zone_id)
    resolved_district = district or (zone["district"] if zone else "Unknown District")
    resolved_state = state or (zone["state"] if zone else "NER")
    resolved_lat = lat if lat is not None else (zone["lat"] if zone else 25.5788)
    resolved_lon = lon if lon is not None else (zone["lon"] if zone else 91.8933)
    normalized_risk = (risk_level or "CRITICAL").upper()

    if zone:
        zone["risk_level"] = normalized_risk

    alert = {
        "alert_id": f"ALT-{uuid4().hex[:8].upper()}",
        "zone_id": zone["zone_id"] if zone else zone_id.strip().upper(),
        "zone_name": zone["name"] if zone else zone_id.strip().upper(),
        "district": resolved_district,
        "state": resolved_state,
        "lat": resolved_lat,
        "lon": resolved_lon,
        "risk_level": normalized_risk,
        "status": "ACTIVE",
        "verified": False,
        "is_test": is_test,
        "message": message
        or f"{'[TEST] ' if is_test else ''}{normalized_risk} landslide alert triggered for {resolved_district}, {resolved_state}",
        "created_at": _utc_now(),
        "history": [{"event": "CREATED", "status": "ACTIVE", "timestamp": _utc_now()}],
    }
    ALERTS_DB.insert(0, alert)
    return alert


@app.get("/api/v1/health")
def api_health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "service": "ner-landslide-ews",
        "zones_count": len(ZONES_DB),
        "alerts_count": len(ALERTS_DB),
        "timestamp": _utc_now(),
    }


@app.get("/api/v1/zones")
def list_zones(state: Optional[str] = Query(default=None)) -> List[Dict[str, Any]]:
    if not state or not state.strip():
        return ZONES_DB
    target = state.strip().lower()
    return [z for z in ZONES_DB if z["state"].lower() == target]


@app.post("/api/v1/zones/{zone_id}/reset")
def reset_zone(zone_id: str) -> Dict[str, Any]:
    zone = _find_zone(zone_id)
    if not zone:
        raise HTTPException(status_code=404, detail=f"Zone '{zone_id}' not found")
    zone["risk_level"] = "LOW"
    return {"status": "reset", "zone": zone}


@app.get("/api/v1/weather")
async def get_weather(
    latitude: float = Query(..., ge=-90, le=90),
    longitude: float = Query(..., ge=-180, le=180),
) -> Dict[str, Any]:
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "precipitation,rain,temperature_2m,wind_speed_10m",
        "hourly": "precipitation,soil_moisture_0_to_1cm",
        "forecast_days": 2,
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.get(url, params=params)
            res.raise_for_status()
            return res.json()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Open-Meteo request failed: {exc}") from exc


@app.get("/api/v1/alerts")
def get_all_alerts(status: Optional[str] = Query(default=None)) -> List[Dict[str, Any]]:
    if not status or not status.strip():
        return ALERTS_DB
    target = status.strip().upper()
    return [a for a in ALERTS_DB if a["status"].upper() == target]


@app.post("/api/v1/alerts/trigger")
def trigger_alert(
    zone_id: Optional[str] = Query(default=None),
    risk_level: str = Query(default="CRITICAL"),
    district: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    lat: Optional[float] = Query(default=None),
    lon: Optional[float] = Query(default=None),
    message: Optional[str] = Query(default=None),
    payload: Optional[AlertTriggerPayload] = None,
) -> Dict[str, Any]:
    resolved_zone_id = payload.zone_id if payload else zone_id
    if not resolved_zone_id or not resolved_zone_id.strip():
        raise HTTPException(status_code=422, detail="zone_id is required")

    alert = _create_alert(
        zone_id=resolved_zone_id,
        risk_level=payload.risk_level if payload else risk_level,
        district=payload.district if payload and payload.district else district,
        state=payload.state if payload and payload.state else state,
        lat=payload.lat if payload and payload.lat is not None else lat,
        lon=payload.lon if payload and payload.lon is not None else lon,
        message=payload.message if payload and payload.message else message,
        is_test=False,
    )
    return {"status": "triggered", "alert": alert}


@app.post("/api/v1/alerts/test")
def trigger_test_alert(
    zone_id: str = Query(default="NER-ML-01"),
    risk_level: str = Query(default="CRITICAL"),
    message: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    alert = _create_alert(
        zone_id=zone_id,
        risk_level=risk_level,
        message=message,
        is_test=True,
    )
    return {"status": "test_triggered", "alert": alert}


@app.post("/api/v1/alerts/generate")
def generate_alert(payload: Optional[AlertTriggerPayload] = None) -> Dict[str, Any]:
    zone_id = payload.zone_id if payload else "NER-ML-01"
    risk_level = payload.risk_level if payload else "HIGH"
    alert = _create_alert(zone_id=zone_id, risk_level=risk_level, is_test=False)
    return {"status": "generated", "alert": alert}


@app.post("/api/v1/alerts/{alert_id}/verify")
def verify_and_dispatch_alert(alert_id: str) -> Dict[str, Any]:
    for alert in ALERTS_DB:
        if alert["alert_id"] == alert_id:
            if alert.get("is_test", False):
                raise HTTPException(status_code=409, detail="Test alerts cannot be verified or dispatched")
            alert["verified"] = True
            alert["status"] = "DISPATCHED"
            alert["verified_at"] = _utc_now()
            alert.setdefault("history", []).append({
                "event": "VERIFIED_AND_DISPATCHED",
                "status": alert["status"],
                "timestamp": alert["verified_at"],
            })
            return {"status": "verified_and_dispatched", "alert": alert}
    raise HTTPException(status_code=404, detail=f"Alert '{alert_id}' not found")


@app.post("/api/v1/alerts/{alert_id}/action")
def alert_action_route(alert_id: str, body: AlertActionPayload) -> Dict[str, Any]:
    for alert in ALERTS_DB:
        if alert["alert_id"] == alert_id:
            if alert.get("is_test", False):
                raise HTTPException(status_code=409, detail="Test alerts cannot be changed through operational actions")
            action_upper = body.action.strip().upper()
            if action_upper not in {"ACKNOWLEDGE", "RESOLVE", "CLOSE", "DISMISS"}:
                raise HTTPException(status_code=422, detail="Action must be ACKNOWLEDGE, RESOLVE, CLOSE, or DISMISS")
            status = {
                "ACKNOWLEDGE": "ACKNOWLEDGED",
                "RESOLVE": "RESOLVED",
                "CLOSE": "RESOLVED",
                "DISMISS": "DISMISSED",
            }[action_upper]
            alert["status"] = status
            alert["last_action"] = action_upper
            alert["notes"] = body.notes
            alert["updated_at"] = _utc_now()
            alert.setdefault("history", []).append({
                "event": action_upper,
                "status": status,
                "timestamp": alert["updated_at"],
                "notes": body.notes,
            })
            return {"status": "updated", "alert": alert}
    raise HTTPException(status_code=404, detail=f"Alert '{alert_id}' not found")


@app.get("/api/v1/reports")
def list_reports() -> List[Dict[str, Any]]:
    return REPORTS_DB


@app.post("/api/v1/reports")
async def submit_report(
    client_report_id: Optional[str] = Form(default=None, max_length=80),
    zone_id: str = Form(default="NER-ML-01"),
    description: str = Form(default="Landslide / crack observation reported"),
    reporter_name: str = Form(default="Field Reporter"),
    location: Optional[str] = Form(default=None),
    latitude: Optional[float] = Form(default=None, ge=-90, le=90),
    longitude: Optional[float] = Form(default=None, ge=-180, le=180),
    photo: Optional[UploadFile] = File(default=None),
) -> Dict[str, Any]:
    if client_report_id:
        existing = next((item for item in REPORTS_DB if item.get("client_report_id") == client_report_id), None)
        if existing:
            return {"status": "already_submitted", "report": existing}
    if not _find_zone(zone_id):
        raise HTTPException(status_code=404, detail=f"Zone '{zone_id}' not found")
    photo_filename = None
    photo_bytes = None
    photo_type = None
    if photo and photo.filename:
        if not (photo.content_type or "").startswith("image/"):
            raise HTTPException(status_code=415, detail="Report attachment must be an image")
        photo_bytes = await photo.read(MAX_REPORT_PHOTO_BYTES + 1)
        if len(photo_bytes) > MAX_REPORT_PHOTO_BYTES:
            raise HTTPException(status_code=413, detail="Report image must be 5 MB or smaller")
        photo_filename = Path(photo.filename).name[:160]
        photo_type = photo.content_type or "application/octet-stream"
    report = {
        "report_id": f"RPT-{uuid4().hex[:8].upper()}",
        "client_report_id": client_report_id,
        "zone_id": _find_zone(zone_id)["zone_id"],
        "description": description,
        "reporter_name": reporter_name,
        "location": location,
        "latitude": latitude,
        "longitude": longitude,
        "photo_filename": photo_filename,
        "photo_url": None,
        "status": "PENDING_REVIEW",
        "created_at": _utc_now(),
        "history": [{"event": "SUBMITTED", "status": "PENDING_REVIEW", "timestamp": _utc_now()}],
    }
    if photo_bytes is not None:
        REPORT_PHOTOS_DB[report["report_id"]] = {"content": photo_bytes, "content_type": photo_type}
        report["photo_url"] = f"/api/v1/reports/{report['report_id']}/photo"
    REPORTS_DB.insert(0, report)
    return {"status": "submitted", "report": report}


@app.get("/api/v1/reports/{report_id}/photo")
def get_report_photo(report_id: str) -> Response:
    photo = REPORT_PHOTOS_DB.get(report_id)
    if not photo:
        raise HTTPException(status_code=404, detail="Report photo not found")
    return Response(
        content=photo["content"],
        media_type=photo["content_type"],
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/v1/reports/{report_id}/verify")
def review_report(report_id: str, body: ReportReviewPayload) -> Dict[str, Any]:
    for report in REPORTS_DB:
        if report["report_id"] == report_id:
            report["status"] = body.status
            report["review_notes"] = body.notes
            report["reviewed_at"] = _utc_now()
            report.setdefault("history", []).append({
                "event": body.status,
                "status": body.status,
                "timestamp": report["reviewed_at"],
                "notes": body.notes,
            })
            return {"status": "reviewed", "report": report}
    raise HTTPException(status_code=404, detail=f"Report '{report_id}' not found")


@app.get("/api/v1/telemetry/history")
def get_telemetry_history(
    zone_id: str = Query(..., min_length=1),
    hours: int = Query(default=24, ge=1, le=168),
    limit: int = Query(default=2000, ge=1, le=5000),
) -> List[Dict[str, Any]]:
    """Return real recorded telemetry for one zone, oldest first, within the requested window."""
    zone = _find_zone(zone_id)
    if not zone:
        raise HTTPException(status_code=404, detail=f"Zone '{zone_id}' not found")

    cutoff = datetime.now(timezone.utc).timestamp() - (hours * 60 * 60)
    records = [
        item for item in TELEMETRY_HISTORY_DB
        if item["zone_id"] == zone["zone_id"]
        and datetime.fromisoformat(item["recorded_at"]).timestamp() >= cutoff
    ]
    return records[-limit:]


@app.post("/api/v1/model/predict")
def predict_model(payload: ModelPredictionPayload) -> Dict[str, Any]:
    missing = [feature for feature in MODEL_FEATURES if feature not in payload.features]
    if missing:
        raise HTTPException(status_code=422, detail={"message": "All model features are required", "missing": missing})
    try:
        result = _get_risk_engine().score(payload.features)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Risk model unavailable: {exc}") from exc
    result["is_test"] = payload.is_test
    result["warning"] = "Prototype output from a model trained on synthetic data; not an operational warning."
    return result


@app.get("/api/v1/model/evaluation")
def get_model_evaluation() -> Dict[str, Any]:
    try:
        from .models.train_model import evaluate_synthetic_holdout

        result = evaluate_synthetic_holdout(_get_risk_engine().model)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Model evaluation unavailable: {exc}") from exc
    return {
        **result,
        "validation_status": "synthetic_holdout_only",
        "message": "These metrics measure a synthetic holdout set. They do not establish real-world or historical-event accuracy.",
    }


@app.post("/api/v1/model/evaluation/history")
async def evaluate_historical_events(file: UploadFile = File(...)) -> Dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=415, detail="Upload a CSV file with verified historical labels")
    content = await file.read(MAX_EVALUATION_CSV_BYTES + 1)
    if len(content) > MAX_EVALUATION_CSV_BYTES:
        raise HTTPException(status_code=413, detail="CSV must be 5 MB or smaller")
    try:
        dataset = pd.read_csv(BytesIO(content))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not read the uploaded CSV") from exc
    required = MODEL_FEATURES + ["landslide_occurred"]
    missing = [column for column in required if column not in dataset.columns]
    if missing:
        raise HTTPException(status_code=422, detail={"message": "CSV is missing required columns", "missing": missing})
    if len(dataset) < 2 or len(dataset) > 10000:
        raise HTTPException(status_code=422, detail="CSV must contain 2 to 10,000 labeled rows")
    dataset = dataset[required].apply(pd.to_numeric, errors="coerce").dropna()
    labels = dataset["landslide_occurred"]
    if dataset.empty or not labels.isin([0, 1]).all() or labels.nunique() != 2:
        raise HTTPException(status_code=422, detail="Labels must contain both classes encoded as 0 or 1, with complete numeric feature data")
    try:
        model = _get_risk_engine().model
        probabilities = model.predict_proba(dataset[MODEL_FEATURES])[:, 1]
        predicted = (probabilities >= 0.5).astype(int)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Risk model unavailable: {exc}") from exc
    return {
        "precision": float(precision_score(labels, predicted, zero_division=0)),
        "recall": float(recall_score(labels, predicted, zero_division=0)),
        "pr_auc": float(average_precision_score(labels, probabilities)),
        "sample_count": int(len(dataset)),
        "positive_count": int(labels.sum()),
        "validation_status": "uploaded_historical_labels",
        "message": "Metrics apply only to the uploaded labeled rows; the file was evaluated in memory and not saved.",
    }

@app.post("/api/v1/telemetry")
def ingest_telemetry(data: TelemetryPayload) -> Dict[str, Any]:
    zone = _find_zone(data.zone_id)
    if not zone:
        raise HTTPException(status_code=404, detail=f"Zone '{data.zone_id}' not found")

    # Normalize the model/simulator contract into the dashboard/API contract.
    rainfall_mm = data.rainfall_mm
    if rainfall_mm is None:
        rainfall_mm = data.rain_24h_mm if data.rain_24h_mm is not None else (data.rain_1h_mm or 0.0)
    soil_moisture = data.soil_moisture
    if soil_moisture is None:
        soil_moisture = (data.soil_moisture_pct / 100.0) if data.soil_moisture_pct is not None else 0.0
    tilt_deg = data.tilt_deg if data.tilt_deg is not None else (data.inclinometer_tilt_deg or 0.0)
    pore_pressure_kpa = data.pore_pressure_kpa or 0.0

    computed_risk = "LOW"
    if rainfall_mm >= 100 or tilt_deg >= 8.0:
        computed_risk = "CRITICAL"
    elif rainfall_mm >= 60 or tilt_deg >= 4.0:
        computed_risk = "HIGH"
    elif rainfall_mm >= 30:
        computed_risk = "MODERATE"

    zone["rainfall_mm"] = rainfall_mm
    zone["soil_moisture"] = soil_moisture
    zone["tilt_deg"] = tilt_deg
    zone["pore_pressure_kpa"] = pore_pressure_kpa
    zone["risk_level"] = computed_risk

    # Simulator and explicitly marked test readings may update diagnostics but never create
    # an operational alert that can be verified/dispatched or sound the emergency siren.
    alert = None
    if not data.is_test and computed_risk in {"HIGH", "CRITICAL"}:
        alert = _create_alert(
            zone_id=data.zone_id,
            risk_level=computed_risk,
            message=f"Telemetry threshold exceeded ({rainfall_mm} mm rain, {tilt_deg} deg tilt)",
        )

    # Save the actual sensor reading and calculated risk for historical replay.
    TELEMETRY_HISTORY_DB.append({
        "record_id": f"TEL-{uuid4().hex[:10].upper()}",
        "zone_id": zone["zone_id"],
        "recorded_at": _utc_now(),
        "rainfall_mm": rainfall_mm,
        "soil_moisture": soil_moisture,
        "tilt_deg": tilt_deg,
        "pore_pressure_kpa": pore_pressure_kpa,
        "risk_level": computed_risk,
        "is_test": data.is_test,
    })
    if len(TELEMETRY_HISTORY_DB) > 5000:
        del TELEMETRY_HISTORY_DB[:-5000]
    return {
        "status": "test_ingested" if data.is_test else "ingested",
        "zone_id": zone["zone_id"],
        "computed_risk": computed_risk,
        "alert_created": alert is not None,
        "alert": alert,
    }


@app.post("/api/v1/sensors/update")
def update_sensors(data: TelemetryPayload) -> Dict[str, Any]:
    return ingest_telemetry(data)


@app.post("/api/v1/simulate")
def simulate_stress(sim: SimulatePayload) -> Dict[str, Any]:
    zone = _find_zone(sim.zone_id)
    base_rain = zone["rainfall_mm"] if zone else 65.0
    simulated_rain = round(base_rain * sim.rainfall_multiplier, 2)
    risk = (sim.risk_level or ("CRITICAL" if simulated_rain >= 90 else "HIGH")).upper()
    alert = _create_alert(
        zone_id=sim.zone_id,
        risk_level=risk,
        message=f"[SIMULATION] Simulation run with rainfall={simulated_rain} mm",
        is_test=True,
    )
    return {
        "status": "simulated",
        "zone_id": sim.zone_id,
        "simulated_rainfall_mm": simulated_rain,
        "alert": alert,
    }


FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/")
    def serve_frontend():
        index_file = FRONTEND_DIR / "index.html"
        if index_file.exists():
            return FileResponse(str(index_file))
        return {"status": "ok", "message": "NER Landslide EWS backend running"}

