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

DASHBOARD_DIR = Path(__file__).resolve().parent / "dashboard"
app.mount("/", StaticFiles(directory=str(DASHBOARD_DIR), html=True), name="static")

from datetime import datetime, timezone
from uuid import uuid4
from pydantic import BaseModel

class AlertDispatchRequest(BaseModel):
    action: str = "dispatch"  # "verify", "dispatch", or "resolve"
    notes: str | None = None

DEFAULT_PRECAUTIONS = {
    "CRITICAL": [
        "Evacuate settlements and structures at the toe or crown of the slope immediately.",
        "Stop all heavy and night-time vehicle movement along affected hill corridors.",
        "Activate emergency response teams and open relief shelter assembly points.",
    ],
    "HIGH": [
        "Restrict non-essential transit and monitor road cuts continuously.",
        "Clear roadside drains and culverts to prevent slope waterlogging.",
        "Place quick-response machinery and medical units on standby.",
    ],
    "MODERATE": [
        "Issue public advisory for cautious travel during intense rainfall.",
        "Inspect retaining walls, culverts, and drainage channels.",
        "Keep field observers and local ward teams on watch.",
    ],
    "LOW": [
        "Continue routine sensor telemetry and rainfall monitoring.",
        "Maintain baseline drainage and slope inspection schedule.",
    ],
}

ZONE_LOCATIONS = {
    "NER-ML-01": {"district": "East Khasi Hills, Meghalaya", "lat": 25.5788, "lon": 91.8933},
}

ALERTS_STORE: list[dict] = []

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def create_alert(
    zone_id: str,
    risk_level: str,
    message: str,
    district: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    precautions: list[str] | None = None,
) -> dict:
    level = risk_level.upper()
    loc = ZONE_LOCATIONS.get(zone_id, {"district": district or "NER Corridor", "lat": lat or 25.5788, "lon": lon or 91.8933})
    alert = {
        "id": f"ALT-{uuid4().hex[:8].upper()}",
        "zone_id": zone_id,
        "district": district or loc["district"],
        "lat": lat if lat is not None else loc["lat"],
        "lon": lon if lon is not None else loc["lon"],
        "risk_level": level,
        "message": message,
        "precautions": precautions or DEFAULT_PRECAUTIONS.get(level, DEFAULT_PRECAUTIONS["MODERATE"]),
        "status": "active",
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "history": [
            {"event": "generated", "status": "active", "timestamp": _now_iso(), "note": message}
        ],
    }
    ALERTS_STORE.insert(0, alert)
    return alert

@app.get("/api/v1/alerts")
def list_alerts(status: str | None = None):
    items = ALERTS_STORE
    if status:
        items = [a for a in items if a["status"].lower() == status.lower()]
    active = [a for a in ALERTS_STORE if a["status"] in ("active", "verified", "dispatched")]
    return {
        "active_count": len(active),
        "total_count": len(ALERTS_STORE),
        "active_alerts": active,
        "history": items,
    }

@app.post("/api/v1/alerts/test")
def trigger_test_alert(zone_id: str = "NER-ML-01", risk_level: str = "CRITICAL"):
    alert = create_alert(
        zone_id=zone_id,
        risk_level=risk_level,
        message=f"{risk_level.upper()} landslide warning triggered for {zone_id} due to severe rainfall & soil saturation.",
    )
    return {"ok": True, "alert": alert}

@app.post("/api/v1/alerts/{alert_id}/action")
def update_alert_action(alert_id: str, payload: AlertDispatchRequest):
    for alert in ALERTS_STORE:
        if alert["id"] == alert_id:
            status_map = {
                "verify": "verified",
                "dispatch": "dispatched",
                "resolve": "resolved",
            }
            new_status = status_map.get(payload.action.lower(), "dispatched")
            alert["status"] = new_status
            alert["updated_at"] = _now_iso()
            alert["history"].append({
                "event": payload.action.lower(),
                "status": new_status,
                "timestamp": alert["updated_at"],
                "note": payload.notes or f"Alert marked as {new_status}",
            })
            return {"ok": True, "alert": alert}
    return {"ok": False, "detail": "Alert not found"}

from datetime import datetime, timezone
from uuid import uuid4
from pydantic import BaseModel

class AlertActionPayload(BaseModel):
    action: str = "dispatch"  # "verify", "dispatch", or "resolve"
    notes: str | None = None

ALERT_PRECAUTIONS = {
    "CRITICAL": [
        "Evacuate settlements and structures along the slope toe and crown immediately.",
        "Halt heavy and night-time transit on vulnerable hill corridors.",
        "Activate disaster response teams and open emergency shelters.",
    ],
    "HIGH": [
        "Restrict non-essential movement and monitor road cuts continuously.",
        "Clear roadside drains and culverts to relieve slope water pressure.",
        "Keep response machinery and medical support on standby.",
    ],
    "MODERATE": [
        "Issue travel caution advisory during intense rainfall.",
        "Inspect drainage channels, retaining walls, and culverts.",
        "Keep local ward and field observers on alert.",
    ],
    "LOW": [
        "Continue routine rainfall, moisture, and tilt sensor monitoring.",
        "Maintain standard drainage and slope inspection schedules.",
    ],
}

ALERTS_DB: list[dict] = []

def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()

def push_alert(
    zone_id: str,
    district: str,
    lat: float,
    lon: float,
    risk_level: str,
    message: str,
) -> dict:
    level = risk_level.upper()
    entry = {
        "id": f"ALT-{uuid4().hex[:8].upper()}",
        "zone_id": zone_id,
        "district": district,
        "lat": lat,
        "lon": lon,
        "risk_level": level,
        "message": message,
        "precautions": ALERT_PRECAUTIONS.get(level, ALERT_PRECAUTIONS["MODERATE"]),
        "status": "active",
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
        "history": [
            {"event": "created", "status": "active", "at": _utc_now(), "note": message}
        ],
    }
    ALERTS_DB.insert(0, entry)
    return entry

@app.get("/api/v1/alerts")
def get_alerts():
    active = [a for a in ALERTS_DB if a["status"] != "resolved"]
    return {
        "active_count": len(active),
        "total_count": len(ALERTS_DB),
        "active_alerts": active,
        "history": ALERTS_DB,
    }

@app.post("/api/v1/alerts/trigger")
def trigger_alert(
    zone_id: str = "NER-ML-01",
    district: str = "East Khasi Hills, Meghalaya",
    lat: float = 25.5788,
    lon: float = 91.8933,
    risk_level: str = "CRITICAL",
    message: str | None = None,
):
    alert = push_alert(
        zone_id=zone_id,
        district=district,
        lat=lat,
        lon=lon,
        risk_level=risk_level,
        message=message or f"{risk_level.upper()} landslide alert for {zone_id} ({district}).",
    )
    return {"ok": True, "alert": alert}

@app.post("/api/v1/alerts/{alert_id}/action")
def act_on_alert(alert_id: str, body: AlertActionPayload):
    action_map = {
        "verify": "verified",
        "dispatch": "dispatched",
        "resolve": "resolved",
    }
    for alert in ALERTS_DB:
        if alert["id"] == alert_id:
            new_status = action_map.get(body.action.lower(), "dispatched")
            alert["status"] = new_status
            alert["updated_at"] = _utc_now()
            alert["history"].append({
                "event": body.action.lower(),
                "status": new_status,
                "at": alert["updated_at"],
                "note": body.notes or f"Alert marked {new_status}",
            })
            return {"ok": True, "alert": alert}
    return {"ok": False, "detail": "Alert not found"}

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import uuid4
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# If `app` is already created above in your main.py, reuse that `app` instance.

UPLOAD_DIR = Path("/tmp/ner_ews_uploads")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

RISK_COLORS = {
    "CRITICAL": "#ef4444",  # Red
    "HIGH": "#f97316",      # Orange
    "MODERATE": "#eab308",  # Yellow
    "LOW": "#22c55e",       # Green
}

PRECAUTIONS_BY_TIER = {
    "CRITICAL": [
        "Evacuate settlements and structures at slope toe and crown immediately.",
        "Halt heavy and night-time traffic along vulnerable hill corridors.",
        "Activate SDRF/NDRF response teams and open emergency shelters.",
    ],
    "HIGH": [
        "Restrict non-essential travel and patrol active road-cut sections.",
        "Clear roadside drains and culverts to prevent waterlogging.",
        "Keep earth-moving machinery and medical teams on standby.",
    ],
    "MODERATE": [
        "Issue weather & slope caution advisory during heavy rain bursts.",
        "Inspect retaining walls, drainage channels, and culverts.",
        "Keep village ward volunteers and field observers on watch.",
    ],
    "LOW": [
        "Continue routine rainfall, moisture, and tilt telemetry.",
        "Maintain regular drainage and slope inspection schedule.",
    ],
}

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

# 1 & 2 & 3: All 8 NER States, Zones, Sensors, Roads, Villages & AI Risk Scoring
NER_ZONES: list[dict] = [
    {
        "zone_id": "NER-AR-01",
        "state": "Arunachal Pradesh",
        "district": "Tawang / West Kameng",
        "location": "Bomdila–Tawang Pass",
        "lat": 27.2645,
        "lon": 92.4239,
        "road": "NH-13 (Bhalukpong–Tawang)",
        "road_status": "Restricted",
        "villages": ["Dirang", "Morshing", "Lhou"],
        "rainfall_mm": 68.0,
        "soil_moisture_pct": 74.0,
        "ground_movement_mm": 11.4,
        "temperature_c": 12.5,
        "humidity_pct": 89.0,
        "priority_rank": 1,
    },
    {
        "zone_id": "NER-AS-01",
        "state": "Assam",
        "district": "Dima Hasao",
        "location": "Haflong–Jatinga Escarpment",
        "lat": 25.1631,
        "lon": 93.0167,
        "road": "NH-27 / Harangajao Hill Link",
        "road_status": "Open",
        "villages": ["Jatinga", "Mahur", "Harangajao"],
        "rainfall_mm": 52.0,
        "soil_moisture_pct": 66.0,
        "ground_movement_mm": 7.8,
        "temperature_c": 22.0,
        "humidity_pct": 86.0,
        "priority_rank": 3,
    },
    {
        "zone_id": "NER-MN-01",
        "state": "Manipur",
        "district": "Noney / Tamenglong",
        "location": "Makhuam–Noney Hill Stretch",
        "lat": 24.8550,
        "lon": 93.5360,
        "road": "NH-37 (Imphal–Jiribam)",
        "road_status": "Open",
        "villages": ["Noney", "Khaibung", "Rengpang"],
        "rainfall_mm": 44.0,
        "soil_moisture_pct": 61.0,
        "ground_movement_mm": 6.2,
        "temperature_c": 19.5,
        "humidity_pct": 84.0,
        "priority_rank": 4,
    },
    {
        "zone_id": "NER-ML-01",
        "state": "Meghalaya",
        "district": "East Khasi Hills",
        "location": "Sohra–Dawki Steep Gorge",
        "lat": 25.2702,
        "lon": 91.7323,
        "road": "NH-206 (Shillong–Dawki)",
        "road_status": "Restricted",
        "villages": ["Mawsmai", "Nohkalikai Toe", "Pynursla"],
        "rainfall_mm": 84.0,
        "soil_moisture_pct": 82.0,
        "ground_movement_mm": 14.2,
        "temperature_c": 17.8,
        "humidity_pct": 93.0,
        "priority_rank": 2,
    },
    {
        "zone_id": "NER-MZ-01",
        "state": "Mizoram",
        "district": "Aizawl",
        "location": "Hlimen–Luangmual Ridge",
        "lat": 23.7271,
        "lon": 92.7176,
        "road": "NH-6 (Aizawl–Silchar)",
        "road_status": "Open",
        "villages": ["Hlimen", "Luangmual", "Selesih"],
        "rainfall_mm": 38.0,
        "soil_moisture_pct": 58.0,
        "ground_movement_mm": 5.1,
        "temperature_c": 20.4,
        "humidity_pct": 82.0,
        "priority_rank": 5,
    },
    {
        "zone_id": "NER-NL-01",
        "state": "Nagaland",
        "district": "Kohima",
        "location": "Phesama–Kohima Bypass Cut",
        "lat": 25.6751,
        "lon": 94.1086,
        "road": "NH-2 (Dimapur–Kohima)",
        "road_status": "Open",
        "villages": ["Phesama", "Viswema", "Kigwema"],
        "rainfall_mm": 29.0,
        "soil_moisture_pct": 52.0,
        "ground_movement_mm": 4.0,
        "temperature_c": 18.2,
        "humidity_pct": 79.0,
        "priority_rank": 6,
    },
    {
        "zone_id": "NER-SK-01",
        "state": "Sikkim",
        "district": "Gangtok / Mangan",
        "location": "Chungthang–Mangan Valley Slope",
        "lat": 27.6036,
        "lon": 88.6456,
        "road": "NH-310A (Gangtok–Chungthang)",
        "road_status": "Blocked",
        "villages": ["Mangan", "Singh Hik", "Toong"],
        "rainfall_mm": 72.0,
        "soil_moisture_pct": 78.0,
        "ground_movement_mm": 12.8,
        "temperature_c": 11.4,
        "humidity_pct": 91.0,
        "priority_rank": 1,
    },
    {
        "zone_id": "NER-TR-01",
        "state": "Tripura",
        "district": "Dhalai / North Tripura",
        "location": "Longtharai–Jampui Hill Sector",
        "lat": 23.9500,
        "lon": 91.8500,
        "road": "NH-208 (Ambassa–Jampui)",
        "road_status": "Open",
        "villages": ["Vanghmun", "Khedachhara", "Manu"],
        "rainfall_mm": 18.0,
        "soil_moisture_pct": 44.0,
        "ground_movement_mm": 2.1,
        "temperature_c": 24.5,
        "humidity_pct": 76.0,
        "priority_rank": 7,
    },
]

def evaluate_zone_ai(zone: dict) -> dict:
    rain = float(zone["rainfall_mm"])
    moisture = float(zone["soil_moisture_pct"])
    movement = float(zone["ground_movement_mm"])
    humidity = float(zone["humidity_pct"])

    raw_score = (rain * 0.42) + (moisture * 0.45) + (movement * 2.6) + max(0.0, (humidity - 75.0) * 0.25)
    score = round(min(99.0, max(5.0, raw_score)), 1)

    if score >= 78:
        tier = "CRITICAL"
        window = "Next 0–6 hours (Immediate hazard window)"
    elif score >= 58:
        tier = "HIGH"
        window = "Next 6–18 hours (Elevated instability window)"
    elif score >= 36:
        tier = "MODERATE"
        window = "Next 18–36 hours (Watch window under continued rain)"
    else:
        tier = "LOW"
        window = "Next 24–48 hours (Stable baseline)"

    reasons = []
    if rain >= 55:
        reasons.append(f"heavy rainfall ({rain:.1f} mm/hr) increasing pore-water pressure")
    if moisture >= 70:
        reasons.append(f"high soil moisture saturation ({moisture:.1f}%)")
    if movement >= 9.0:
        reasons.append(f"measurable slope creep/movement ({movement:.1f} mm)")
    if not reasons:
        reasons.append(f"moderate combined moisture ({moisture:.1f}%) and rainfall ({rain:.1f} mm/hr)")

    return {
        **zone,
        "risk_score": score,
        "risk_tier": tier,
        "risk_color": RISK_COLORS[tier],
        "danger_window": window,
        "explanation": f"Classified {tier} ({score}/100) due to " + ", ".join(reasons) + ".",
        "precautions": PRECAUTIONS_BY_TIER[tier],
    }

# 4: Alerts & History
ALERTS_STORE: list[dict] = []

def create_alert_record(zone: dict, custom_message: Optional[str] = None) -> dict:
    assessed = evaluate_zone_ai(zone)
    tier = assessed["risk_tier"]
    msg = custom_message or (
        f"{tier} landslide alert in {assessed['location']} ({assessed['district']}, {assessed['state']}): "
        f"Score {assessed['risk_score']}/100 along {assessed['road']}."
    )
    record = {
        "id": f"ALT-{uuid4().hex[:8].upper()}",
        "zone_id": assessed["zone_id"],
        "state": assessed["state"],
        "district": assessed["district"],
        "location": assessed["location"],
        "road": assessed["road"],
        "villages": assessed["villages"],
        "lat": assessed["lat"],
        "lon": assessed["lon"],
        "risk_level": tier,
        "risk_score": assessed["risk_score"],
        "message": msg,
        "precautions": assessed["precautions"],
        "status": "active",
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "history": [{"event": "generated", "status": "active", "at": _now_iso(), "note": msg}],
    }
    ALERTS_STORE.insert(0, record)
    return record

# Seed initial active & historical alerts so users immediately see alerts on load
for _z in NER_ZONES:
    _a = evaluate_zone_ai(_z)
    if _a["risk_tier"] in ("CRITICAL", "HIGH"):
        create_alert_record(_z)

# 5: Citizen Reports
CITIZEN_REPORTS: list[dict] = [
    {
        "id": "RPT-1001",
        "reporter_name": "Rohan Lyngdoh",
        "state": "Meghalaya",
        "district": "East Khasi Hills",
        "zone_id": "NER-ML-01",
        "lat": 25.2740,
        "lon": 91.7350,
        "issue_type": "slope_crack",
        "road_impact": "Partial Lane Closure",
        "description": "Fresh tension cracks ~15m above road cut near Nohkalikai approach after heavy rain.",
        "photo_url": None,
        "verification_status": "verified",
        "admin_note": "Confirmed by field engineer; traffic speed cap enforced.",
        "created_at": "2026-11-30T06:15:00+00:00",
    }
]

# 6: Historical Incident Records
HISTORICAL_INCIDENTS: list[dict] = [
    {
        "id": "INC-2025-08",
        "date": "2025-07-14",
        "state": "Meghalaya",
        "district": "East Khasi Hills",
        "location": "Sohra Gorge Sector",
        "severity": "CRITICAL",
        "road_affected": "NH-206",
        "summary": "Debris slide following 140+ mm daily rainfall; cleared within 18 hours.",
    },
    {
        "id": "INC-2025-05",
        "date": "2025-06-22",
        "state": "Arunachal Pradesh",
        "district": "Tawang / West Kameng",
        "location": "Bomdila–Tawang Stretch",
        "severity": "HIGH",
        "road_affected": "NH-13",
        "summary": "Slope toe slippage and boulder fall; temporary convoy hold and drainage diversion.",
    },
    {
        "id": "INC-2024-11",
        "date": "2024-08-03",
        "state": "Sikkim",
        "district": "Gangtok / Mangan",
        "location": "Mangan Hill Corridor",
        "severity": "CRITICAL",
        "road_affected": "NH-310A",
        "summary": "Multi-point embankment slump during monsoon cloudburst; relief shelter activated.",
    },
    {
        "id": "INC-2024-04",
        "date": "2024-06-11",
        "state": "Assam",
        "district": "Dima Hasao",
        "location": "Jatinga Escarpment",
        "severity": "MODERATE",
        "road_affected": "NH-27",
        "summary": "Surface mudflow over roadside drain; cleared and slope stabilized.",
    },
]

class SensorUpdatePayload(BaseModel):
    zone_id: str
    rainfall_mm: float
    soil_moisture_pct: float
    ground_movement_mm: float
    temperature_c: float = 18.0
    humidity_pct: float = 85.0
    simulate_storm: bool = False
    trigger_alert: bool = True

class AlertActionInput(BaseModel):
    action: str  # "verify", "dispatch", "resolve"
    notes: Optional[str] = None

class ReportVerifyInput(BaseModel):
    status: str  # "verified", "rejected", "pending"
    admin_note: Optional[str] = None
    escalate_alert: bool = True

def _find_zone(zone_id: str) -> dict:
    for z in NER_ZONES:
        if z["zone_id"] == zone_id:
            return z
    raise HTTPException(status_code=404, detail=f"Zone {zone_id} not found")

@app.get("/api/v1/health")
def api_health():
    return {"status": "ok", "zones": len(NER_ZONES), "alerts": len(ALERTS_STORE)}

@app.get("/api/v1/zones")
def list_zones(state: Optional[str] = None):
    items = [evaluate_zone_ai(z) for z in NER_ZONES]
    if state and state.upper() != "ALL":
        items = [x for x in items if x["state"].lower() == state.lower()]
    return {"zones": items}

@app.post("/api/v1/sensors/update")
def update_sensors(payload: SensorUpdatePayload):
    zone = _find_zone(payload.zone_id)
    if payload.simulate_storm:
        zone["rainfall_mm"] = max(payload.rainfall_mm, 92.0)
        zone["soil_moisture_pct"] = max(payload.soil_moisture_pct, 88.0)
        zone["ground_movement_mm"] = max(payload.ground_movement_mm, 15.5)
        zone["humidity_pct"] = max(payload.humidity_pct, 95.0)
        zone["road_status"] = "Blocked"
    else:
        zone["rainfall_mm"] = payload.rainfall_mm
        zone["soil_moisture_pct"] = payload.soil_moisture_pct
        zone["ground_movement_mm"] = payload.ground_movement_mm
        zone["temperature_c"] = payload.temperature_c
        zone["humidity_pct"] = payload.humidity_pct

    assessed = evaluate_zone_ai(zone)
    created_alert = None
    if payload.trigger_alert and assessed["risk_tier"] in ("CRITICAL", "HIGH"):
        created_alert = create_alert_record(zone)
    return {"ok": True, "zone": assessed, "alert": created_alert}

@app.post("/api/v1/zones/{zone_id}/reset")
def reset_zone(zone_id: str):
    zone = _find_zone(zone_id)
    zone["rainfall_mm"] = 14.0
    zone["soil_moisture_pct"] = 42.0
    zone["ground_movement_mm"] = 1.8
    zone["humidity_pct"] = 74.0
    zone["road_status"] = "Open"
    return {"ok": True, "zone": evaluate_zone_ai(zone)}

@app.get("/api/v1/alerts")
def get_all_alerts():
    active = [a for a in ALERTS_STORE if a["status"] != "resolved"]
    return {
        "active_count": len(active),
        "total_count": len(ALERTS_STORE),
        "active_alerts": active,
        "history": ALERTS_STORE,
    }

@app.post("/api/v1/alerts/generate")
def generate_alert_route(zone_id: str = "NER-ML-01", message: Optional[str] = None):
    zone = _find_zone(zone_id)
    record = create_alert_record(zone, custom_message=message)
    return {"ok": True, "alert": record}

@app.post("/api/v1/alerts/{alert_id}/action")
def alert_action_route(alert_id: str, payload: AlertActionInput):
    status_map = {"verify": "verified", "dispatch": "dispatched", "resolve": "resolved"}
    for alert in ALERTS_STORE:
        if alert["id"] == alert_id:
            new_status = status_map.get(payload.action.lower(), "dispatched")
            alert["status"] = new_status
            alert["updated_at"] = _now_iso()
            alert["history"].append({
                "event": payload.action.lower(),
                "status": new_status,
                "at": alert["updated_at"],
                "note": payload.notes or f"Updated to {new_status}",
            })
            return {"ok": True, "alert": alert}
    raise HTTPException(status_code=404, detail="Alert not found")

@app.get("/api/v1/reports")
def list_reports():
    return {"reports": CITIZEN_REPORTS}

@app.post("/api/v1/reports")
async def submit_citizen_report(
    reporter_name: str = Form(...),
    state: str = Form("Meghalaya"),
    district: str = Form("East Khasi Hills"),
    zone_id: str = Form("NER-ML-01"),
    lat: float = Form(...),
    lon: float = Form(...),
    issue_type: str = Form("slope_crack"),
    road_impact: str = Form("Partial Lane Closure"),
    description: str = Form(...),
    photo: UploadFile | None = File(None),
):
    photo_url = None
    if photo and photo.filename:
        safe_name = f"{uuid4().hex[:8]}_{Path(photo.filename).name.replace(' ', '_')}"
        dest = UPLOAD_DIR / safe_name
        dest.write_bytes(await photo.read())
        photo_url = f"/api/v1/uploads/{safe_name}"

    report = {
        "id": f"RPT-{uuid4().hex[:6].upper()}",
        "reporter_name": reporter_name.strip() or "Field Citizen",
        "state": state,
        "district": district,
        "zone_id": zone_id,
        "lat": lat,
        "lon": lon,
        "issue_type": issue_type,
        "road_impact": road_impact,
        "description": description.strip(),
        "photo_url": photo_url,
        "verification_status": "pending",
        "admin_note": None,
        "created_at": _now_iso(),
    }
    CITIZEN_REPORTS.insert(0, report)
    return {"ok": True, "report": report}

@app.get("/api/v1/uploads/{filename}")
def serve_uploaded_photo(filename: str):
    target = UPLOAD_DIR / Path(filename).name
    if not target.exists():
        raise HTTPException(status_code=404, detail="Photo not found")
    return FileResponse(target)

@app.post("/api/v1/reports/{report_id}/verify")
def verify_citizen_report(report_id: str, payload: ReportVerifyInput):
    for rpt in CITIZEN_REPORTS:
        if rpt["id"] == report_id:
            rpt["verification_status"] = payload.status
            rpt["admin_note"] = payload.admin_note or f"Marked {payload.status} by control room admin."
            generated_alert = None
            if payload.status == "verified" and payload.escalate_alert:
                try:
                    zone = _find_zone(rpt["zone_id"])
                    if rpt["issue_type"] in ("road_blockage", "slope_crack", "mudflow"):
                        zone["ground_movement_mm"] = max(float(zone["ground_movement_mm"]), 12.5)
                        if rpt["issue_type"] == "road_blockage":
                            zone["road_status"] = "Blocked"
                    generated_alert = create_alert_record(
                        zone,
                        custom_message=f"Verified citizen report ({rpt['issue_type']}) at {rpt['lat']}, {rpt['lon']}: {rpt['description']}",
                    )
                except HTTPException:
                    pass
            return {"ok": True, "report": rpt, "alert": generated_alert}
    raise HTTPException(status_code=404, detail="Report not found")

@app.get("/api/v1/control-room")
def get_control_room_summary():
    assessed_zones = [evaluate_zone_ai(z) for z in NER_ZONES]
    district_map: dict[str, dict] = {}
    for z in assessed_zones:
        key = f"{z['district']} ({z['state']})"
        if key not in district_map:
            district_map[key] = {
                "district": z["district"],
                "state": z["state"],
                "total_zones": 0,
                "critical": 0,
                "high": 0,
                "moderate": 0,
                "low": 0,
                "max_score": 0.0,
            }
        d = district_map[key]
        d["total_zones"] += 1
        d[z["risk_tier"].lower()] += 1
        d["max_score"] = max(d["max_score"], z["risk_score"])

    priority_queue = sorted(
        assessed_zones,
        key=lambda x: (x["risk_score"], -x["priority_rank"]),
        reverse=True,
    )

    roads = [
        {
            "zone_id": z["zone_id"],
            "road": z["road"],
            "state": z["state"],
            "district": z["district"],
            "status": z["road_status"],
            "risk_tier": z["risk_tier"],
        }
        for z in assessed_zones
    ]

    return {
        "district_stats": list(district_map.values()),
        "emergency_priority": priority_queue,
        "road_connectivity": roads,
        "historical_incidents": HISTORICAL_INCIDENTS,
    }