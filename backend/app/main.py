from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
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
# Recent telemetry history for replay; in-memory until persistent storage is configured.
TELEMETRY_HISTORY_DB: List[Dict[str, Any]] = []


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
            return {"status": "verified_and_dispatched", "alert": alert}
    raise HTTPException(status_code=404, detail=f"Alert '{alert_id}' not found")


@app.post("/api/v1/alerts/{alert_id}/action")
def alert_action_route(alert_id: str, body: AlertActionPayload) -> Dict[str, Any]:
    for alert in ALERTS_DB:
        if alert["alert_id"] == alert_id:
            if alert.get("is_test", False):
                raise HTTPException(status_code=409, detail="Test alerts cannot be changed through operational actions")
            action_upper = body.action.strip().upper()
            alert["status"] = "RESOLVED" if action_upper in {"RESOLVE", "CLOSE"} else action_upper
            alert["last_action"] = action_upper
            alert["notes"] = body.notes
            alert["updated_at"] = _utc_now()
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
    return {"status": "submitted", "report": report}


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