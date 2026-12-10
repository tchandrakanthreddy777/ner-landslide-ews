import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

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


class ThresholdPayload(BaseModel):
    high_rainfall_mm: float = Field(default=60, gt=0, le=2000)
    critical_rainfall_mm: float = Field(default=100, gt=0, le=2000)
    high_tilt_deg: float = Field(default=4, gt=0, le=90)
    critical_tilt_deg: float = Field(default=8, gt=0, le=90)


def _database_path() -> Path:
    return Path(os.environ.get("DATABASE_PATH", "backend/data/ews.sqlite3")).resolve()


def _save_records(table: str, records: List[Dict[str, Any]]) -> None:
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            connection.execute(f"DELETE FROM {table}")
            connection.executemany(f"INSERT INTO {table} (id, body) VALUES (?, ?)", [
                (record.get("alert_id") or record.get("report_id"), json.dumps(record)) for record in records
            ])


def _load_records(table: str) -> List[Dict[str, Any]]:
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            rows = connection.execute(f"SELECT body FROM {table}").fetchall()
    records = [json.loads(row[0]) for row in rows]
    return sorted(records, key=lambda record: record.get("created_at", ""), reverse=True)


def _load_threshold_overrides() -> Dict[str, float]:
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, body TEXT NOT NULL)")
            row = connection.execute("SELECT body FROM settings WHERE key = 'alert_thresholds'").fetchone()
    return json.loads(row[0]) if row else {}


def _save_threshold_overrides(overrides: Dict[str, float]) -> None:
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, body TEXT NOT NULL)")
            connection.execute("INSERT OR REPLACE INTO settings (key, body) VALUES ('alert_thresholds', ?)", (json.dumps(overrides),))


def _require_control_token(token: Optional[str]) -> None:
    expected = os.environ.get("ALERT_CONTROL_TOKEN")
    if not expected:
        raise HTTPException(status_code=503, detail="Set ALERT_CONTROL_TOKEN before enabling control-room actions")
    if not token or token != expected:
        raise HTTPException(status_code=403, detail="Authorized control-room token required")


def _model_to_dict(model: BaseModel) -> Dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump()
    return model.dict()


THRESHOLD_OVERRIDE: Dict[str, float] = _load_threshold_overrides()


def _thresholds() -> ThresholdPayload:
    return ThresholdPayload(
        high_rainfall_mm=float(os.environ.get("ALERT_HIGH_RAIN_MM", str(THRESHOLD_OVERRIDE.get("high_rainfall_mm", 60)))),
        critical_rainfall_mm=float(os.environ.get("ALERT_CRITICAL_RAIN_MM", str(THRESHOLD_OVERRIDE.get("critical_rainfall_mm", 100)))),
        high_tilt_deg=float(os.environ.get("ALERT_HIGH_TILT_DEG", str(THRESHOLD_OVERRIDE.get("high_tilt_deg", 4)))),
        critical_tilt_deg=float(os.environ.get("ALERT_CRITICAL_TILT_DEG", str(THRESHOLD_OVERRIDE.get("critical_tilt_deg", 8)))),
    )


ZONES_DB: List[Dict[str, Any]] = [
    {
        "zone_id": "NER-ML-01",
        "name": "East Khasi Hills Escarpment",
        "district": "East Khasi Hills",
        "state": "Meghalaya",
        "affected_locations": ["Sohra", "Laitlyngkot"],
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
        "affected_locations": ["Tadong", "Ranipool"],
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
        "affected_locations": ["Haflong Town", "Maibang"],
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
        "affected_locations": ["Tawang Mountain Pass"],
        "lat": 27.5861,
        "lon": 91.8594,
        "risk_level": "LOW",
        "rainfall_mm": 28.4,
        "soil_moisture": 0.52,
    },
]

ALERTS_DB: List[Dict[str, Any]] = []
REPORTS_DB: List[Dict[str, Any]] = []
ALERTS_DB.extend(_load_records("alerts"))
REPORTS_DB.extend(_load_records("reports"))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _find_zone(zone_id: str) -> Optional[Dict[str, Any]]:
    for zone in ZONES_DB:
        if zone["zone_id"].upper() == zone_id.strip().upper():
            return zone
    return None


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
    if normalized_risk not in {"LOW", "MODERATE", "HIGH", "CRITICAL"}:
        raise HTTPException(status_code=422, detail="risk_level must be LOW, MODERATE, HIGH, or CRITICAL")

    if zone and not is_test:
        zone["risk_level"] = normalized_risk

    alert = {
        "alert_id": f"ALT-{uuid4().hex[:8].upper()}",
        "zone_id": zone["zone_id"] if zone else zone_id.strip().upper(),
        "zone_name": zone["name"] if zone else zone_id.strip().upper(),
        "district": resolved_district,
        "state": resolved_state,
        "affected_locations": zone.get("affected_locations", [resolved_district]) if zone else [resolved_district],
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
    _save_records("alerts", ALERTS_DB)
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
    x_alert_control_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _require_control_token(x_alert_control_token)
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
    x_alert_control_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _require_control_token(x_alert_control_token)
    alert = _create_alert(
        zone_id=zone_id,
        risk_level=risk_level,
        message=message,
        is_test=True,
    )
    return {"status": "test_triggered", "alert": alert}


@app.post("/api/v1/alerts/generate")
def generate_alert(payload: Optional[AlertTriggerPayload] = None, x_alert_control_token: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _require_control_token(x_alert_control_token)
    zone_id = payload.zone_id if payload else "NER-ML-01"
    risk_level = payload.risk_level if payload else "HIGH"
    alert = _create_alert(zone_id=zone_id, risk_level=risk_level, is_test=False)
    return {"status": "generated", "alert": alert}


@app.post("/api/v1/alerts/{alert_id}/verify")
def verify_and_dispatch_alert(alert_id: str, x_alert_control_token: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _require_control_token(x_alert_control_token)
    for alert in ALERTS_DB:
        if alert["alert_id"] == alert_id:
            if alert.get("is_test", False):
                raise HTTPException(status_code=409, detail="Test alerts cannot be verified or dispatched")
            alert["verified"] = True
            alert["status"] = "DISPATCHED"
            alert["verified_at"] = _utc_now()
            alert.setdefault("history", []).append({"event": "VERIFIED_AND_DISPATCHED", "status": alert["status"], "timestamp": alert["verified_at"]})
            _save_records("alerts", ALERTS_DB)
            return {"status": "verified_and_dispatched", "alert": alert}
    raise HTTPException(status_code=404, detail=f"Alert '{alert_id}' not found")


@app.post("/api/v1/alerts/{alert_id}/action")
def alert_action_route(alert_id: str, body: AlertActionPayload, x_alert_control_token: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _require_control_token(x_alert_control_token)
    for alert in ALERTS_DB:
        if alert["alert_id"] == alert_id:
            if alert.get("is_test", False):
                raise HTTPException(status_code=409, detail="Test alerts cannot be changed through operational actions")
            action_upper = body.action.strip().upper()
            if action_upper not in {"ACKNOWLEDGE", "SILENCE", "RESOLVE", "CLOSE"}:
                raise HTTPException(status_code=422, detail="Unsupported alert action")
            alert["status"] = "RESOLVED" if action_upper in {"RESOLVE", "CLOSE"} else action_upper
            alert["last_action"] = action_upper
            alert["notes"] = body.notes
            alert["updated_at"] = _utc_now()
            alert.setdefault("history", []).append({"event": action_upper, "status": alert["status"], "timestamp": alert["updated_at"]})
            _save_records("alerts", ALERTS_DB)
            return {"status": "updated", "alert": alert}
    raise HTTPException(status_code=404, detail=f"Alert '{alert_id}' not found")


@app.get("/api/v1/reports")
def list_reports() -> List[Dict[str, Any]]:
    return REPORTS_DB


@app.post("/api/v1/reports")
async def submit_report(
    zone_id: str = Form(default="NER-ML-01"),
    description: str = Form(default="Landslide / crack observation reported"),
    reporter_name: str = Form(default="Field Reporter"),
    photo: Optional[UploadFile] = File(default=None),
) -> Dict[str, Any]:
    photo_filename = photo.filename if photo else None
    report = {
        "report_id": f"RPT-{uuid4().hex[:8].upper()}",
        "zone_id": zone_id,
        "description": description,
        "reporter_name": reporter_name,
        "photo_filename": photo_filename,
        "created_at": _utc_now(),
    }
    REPORTS_DB.insert(0, report)
    _save_records("reports", REPORTS_DB)
    return {"status": "submitted", "report": report}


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

    limits = _thresholds()
    computed_risk = "LOW"
    if rainfall_mm >= limits.critical_rainfall_mm or tilt_deg >= limits.critical_tilt_deg:
        computed_risk = "CRITICAL"
    elif rainfall_mm >= limits.high_rainfall_mm or tilt_deg >= limits.high_tilt_deg:
        computed_risk = "HIGH"
    elif rainfall_mm >= 30:
        computed_risk = "MODERATE"

    if not data.is_test:
        zone["rainfall_mm"] = rainfall_mm
        zone["soil_moisture"] = soil_moisture
        zone["tilt_deg"] = tilt_deg
        zone["pore_pressure_kpa"] = pore_pressure_kpa
        zone["risk_level"] = computed_risk

    # Simulator and explicitly marked test readings may update diagnostics but never create
    # an operational alert that can be verified/dispatched or sound the emergency siren.
    alert = None
    alert_created = False
    if not data.is_test and computed_risk in {"HIGH", "CRITICAL"}:
        alert = next((item for item in ALERTS_DB
                      if item["zone_id"] == zone["zone_id"]
                      and item["risk_level"] == computed_risk
                      and not item.get("is_test", False)
                      and item["status"] in {"ACTIVE", "DISPATCHED", "SILENCE", "ACKNOWLEDGE"}), None)
        if alert is None:
            alert = _create_alert(
                zone_id=data.zone_id,
                risk_level=computed_risk,
                message=f"Telemetry threshold exceeded ({rainfall_mm} mm rain, {tilt_deg} deg tilt)",
            )
            alert_created = True

    return {
        "status": "test_ingested" if data.is_test else "ingested",
        "zone_id": zone["zone_id"],
        "computed_risk": computed_risk,
        "alert_created": alert_created,
        "alert": alert,
        "thresholds": _model_to_dict(limits),
    }


@app.get("/api/v1/alerts/history")
def alert_history() -> List[Dict[str, Any]]:
    return ALERTS_DB


@app.get("/api/v1/alerts/thresholds")
def get_alert_thresholds() -> Dict[str, float]:
    return _model_to_dict(_thresholds())


@app.put("/api/v1/alerts/thresholds")
def set_alert_thresholds(data: ThresholdPayload, x_alert_control_token: Optional[str] = Header(default=None)) -> Dict[str, float]:
    global THRESHOLD_OVERRIDE
    _require_control_token(x_alert_control_token)
    if data.critical_rainfall_mm <= data.high_rainfall_mm or data.critical_tilt_deg <= data.high_tilt_deg:
        raise HTTPException(status_code=422, detail="Critical thresholds must be greater than high thresholds")
    THRESHOLD_OVERRIDE = _model_to_dict(data)
    _save_threshold_overrides(THRESHOLD_OVERRIDE)
    return THRESHOLD_OVERRIDE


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
