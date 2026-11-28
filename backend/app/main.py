from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List
import httpx
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.models.ml_engine import LandslideRiskEngine

DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "ner_zones.json"
ZONES_META: List[Dict[str, Any]] = json.loads(DATA_PATH.read_text(encoding="utf-8"))

app = FastAPI(title="NER Landslide Early Warning & Risk Monitoring API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

engine = LandslideRiskEngine()

# Live state store
ZONE_STATE: Dict[str, Dict[str, Any]] = {}
ALERTS: List[Dict[str, Any]] = []
CITIZEN_REPORTS: List[Dict[str, Any]] = []
CLIENTS: List[WebSocket] = []


class TelemetryIn(BaseModel):
    zone_id: str
    rain_1h_mm: float = 0.0
    rain_24h_mm: float = 0.0
    rain_48h_mm: float = 0.0
    soil_moisture_pct: float = 40.0
    soil_moisture_delta_3h: float = 0.0
    inclinometer_tilt_deg: float = 0.2
    pore_pressure_kpa: float = 12.0
    timestamp: str | None = None


class SimulationIn(BaseModel):
    zone_id: str
    rain_24h_mm: float
    soil_moisture_pct: float
    inclinometer_tilt_deg: float


class CitizenReportIn(BaseModel):
    zone_id: str
    reporter_name: str = "Field Observer"
    observation: str
    offline_queued_at: str | None = None


async def broadcast(event: dict):
    stale = []
    for ws in CLIENTS:
        try:
            await ws.send_json(event)
        except Exception:
            stale.append(ws)
    for ws in stale:
        if ws in CLIENTS:
            CLIENTS.remove(ws)


def evaluate_and_store(zone_id: str, metrics: dict) -> dict:
    meta = next((z for z in ZONES_META if z["id"] == zone_id), ZONES_META[0])
    combined = {
        **metrics,
        "slope_deg": meta["slope_deg"],
        "geology_fragility": meta["geology_fragility"],
        "ndvi_index": meta["ndvi_index"],
        "road_cut_factor": meta["road_cut_factor"],
    }
    assessment = engine.score(combined)
    record = {
        **meta,
        **metrics,
        **assessment,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    ZONE_STATE[zone_id] = record

    if assessment["tier"] in ("HIGH", "CRITICAL"):
        alert = {
            "id": f"ALT-{len(ALERTS) + 1:04d}",
            "zone_id": zone_id,
            "zone_name": meta["name"],
            "state": meta["state"],
            "tier": assessment["tier"],
            "risk_score": assessment["risk_score"],
            "verified_by_authority": False,
            "dispatched_channels": [],
            "message_en": f"{assessment['tier']} LANDSLIDE RISK ({assessment['risk_score']}/100) at {meta['name']}, {meta['state']}. {assessment['road_status']}.",
            "message_as": f"{meta['name']} ({meta['state']}) অঞ্চলত ভূমিস্খলনৰ সতৰ্কবাৰ্তা ({assessment['risk_score']}/100)। সাৱধানতা অৱলম্বন কৰক।",
            "message_hi": f"{meta['name']} ({meta['state']}) में भूस्खलन चेतावनी ({assessment['risk_score']}/100)। सतर्क रहें और मार्ग से बचें।",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        ALERTS.insert(0, alert)
        del ALERTS[25:]

    return record


async def fetch_live_weather_for_zones():
    """Pulls live precipitation & soil moisture from Open-Meteo for each NER slope."""
    async with httpx.AsyncClient(timeout=8.0) as client:
        for z in ZONES_META:
            try:
                url = (
                    f"https://api.open-meteo.com/v1/forecast"
                    f"?latitude={z['lat']}&longitude={z['lon']}"
                    f"&hourly=precipitation,soil_moisture_9_to_27cm&forecast_days=2"
                )
                resp = await client.get(url)
                if resp.status_code == 200:
                    hourly = resp.json().get("hourly", {})
                    precs = hourly.get("precipitation") or [0.0]
                    moist = hourly.get("soil_moisture_9_to_27cm") or [0.35]
                    rain_1h = float(precs[0] or 0.0)
                    rain_24h = float(sum(x or 0.0 for x in precs[:24]))
                    rain_48h = float(sum(x or 0.0 for x in precs[:48]))
                    sm_pct = float(np_clip((moist[0] or 0.35) * 100.0, 15.0, 95.0))
                else:
                    rain_1h, rain_24h, rain_48h, sm_pct = 2.0, 18.0, 29.0, 44.0
            except Exception:
                rain_1h, rain_24h, rain_48h, sm_pct = 2.0, 18.0, 29.0, 44.0

            evaluate_and_store(
                z["id"],
                {
                    "rain_1h_mm": round(rain_1h, 1),
                    "rain_24h_mm": round(rain_24h, 1),
                    "rain_48h_mm": round(rain_48h, 1),
                    "soil_moisture_pct": round(sm_pct, 1),
                    "soil_moisture_delta_3h": 0.6,
                    "inclinometer_tilt_deg": 0.25,
                    "pore_pressure_kpa": round(10.0 + 0.12 * sm_pct, 1),
                },
            )


def np_clip(val, low, high):
    return max(low, min(high, val))


@app.on_event("startup")
async def startup_event():
    await fetch_live_weather_for_zones()


@app.get("/api/v1/health")
def health_check():
    return {"status": "ok", "zones_monitored": len(ZONE_STATE)}


@app.get("/api/v1/zones")
def get_zones():
    return {
        "zones": list(ZONE_STATE.values()),
        "alerts": ALERTS[:10],
        "citizen_reports": CITIZEN_REPORTS[:15],
    }


@app.post("/api/v1/telemetry")
async def ingest_telemetry(payload: TelemetryIn):
    rec = evaluate_and_store(payload.zone_id, payload.model_dump(exclude={"zone_id", "timestamp"}))
    await broadcast({"type": "zone_update", "zone": rec, "alerts": ALERTS[:5]})
    return {"status": "ingested", "zone": rec}


@app.post("/api/v1/simulate")
async def simulate_stress(sim: SimulationIn):
    current = ZONE_STATE.get(sim.zone_id, {})
    metrics = {
        "rain_1h_mm": round(sim.rain_24h_mm * 0.22, 1),
        "rain_24h_mm": sim.rain_24h_mm,
        "rain_48h_mm": round(sim.rain_24h_mm * 1.45, 1),
        "soil_moisture_pct": sim.soil_moisture_pct,
        "soil_moisture_delta_3h": round(max(0.0, (sim.soil_moisture_pct - 45.0) * 0.25), 1),
        "inclinometer_tilt_deg": sim.inclinometer_tilt_deg,
        "pore_pressure_kpa": round(12.0 + 0.25 * sim.soil_moisture_pct, 1),
        "simulated": True,
    }
    rec = evaluate_and_store(sim.zone_id, metrics)
    await broadcast({"type": "zone_update", "zone": rec, "alerts": ALERTS[:5]})
    return {"simulated_zone": rec, "previous": current}


@app.post("/api/v1/reports")
async def submit_citizen_report(report: CitizenReportIn):
    entry = {
        "id": f"RPT-{len(CITIZEN_REPORTS) + 1:04d}",
        **report.model_dump(),
        "received_at": datetime.now(timezone.utc).isoformat(),
    }
    CITIZEN_REPORTS.insert(0, entry)

    # Boost slight tilt/risk signal if field report mentions crack, slide, or block
    text_lower = report.observation.lower()
    if any(k in text_lower for k in ["crack", "slide", "slip", "block", "fall", "water"]):
        cur = ZONE_STATE.get(report.zone_id)
        if cur:
            updated = evaluate_and_store(
                report.zone_id,
                {
                    "rain_1h_mm": cur.get("rain_1h_mm", 5.0),
                    "rain_24h_mm": max(cur.get("rain_24h_mm", 20.0), 65.0),
                    "rain_48h_mm": max(cur.get("rain_48h_mm", 35.0), 95.0),
                    "soil_moisture_pct": max(cur.get("soil_moisture_pct", 50.0), 68.0),
                    "soil_moisture_delta_3h": 4.5,
                    "inclinometer_tilt_deg": max(cur.get("inclinometer_tilt_deg", 0.3), 1.4),
                    "pore_pressure_kpa": max(cur.get("pore_pressure_kpa", 20.0), 34.0),
                },
            )
            await broadcast({"type": "zone_update", "zone": updated, "alerts": ALERTS[:5]})

    return {"status": "saved", "report": entry}


@app.post("/api/v1/alerts/{alert_id}/verify")
async def verify_and_dispatch_alert(alert_id: str):
    for a in ALERTS:
        if a["id"] == alert_id:
            a["verified_by_authority"] = True
            a["dispatched_channels"] = ["DDMA_DASHBOARD", "MULTILINGUAL_SMS", "NH_HIGHWAY_SIGNAGE"]
            await broadcast({"type": "alert_verified", "alert": a})
            return {"status": "dispatched", "alert": a}
    return {"status": "not_found"}


@app.websocket("/ws/live")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    CLIENTS.append(ws)
    try:
        await ws.send_json({"type": "snapshot", "zones": list(ZONE_STATE.values()), "alerts": ALERTS[:10]})
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        if ws in CLIENTS:
            CLIENTS.remove(ws)
from pathlib import Path
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).resolve().parent / "static"

if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")