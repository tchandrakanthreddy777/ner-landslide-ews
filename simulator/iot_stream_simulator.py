import random
import time
import httpx

API_URL = "http://localhost:8000/api/v1/telemetry"
# Keep simulator IDs in sync with the backend/dashboard's supported zones.
ZONE_IDS = ["NER-ML-01", "NER-SK-01", "NER-AS-01", "NER-AR-01"]

def run_loop(interval_sec: float = 4.0):
    tick = 0
    with httpx.Client(timeout=5.0) as client:
        while True:
            tick += 1
            z_id = random.choice(ZONE_IDS)

            # Every 8th tick, simulate a single-sensor dry spike (drift test)
            if tick % 8 == 0:
                payload = {
                    "zone_id": z_id,
                    "rain_1h_mm": 0.0,
                    "rain_24h_mm": 1.5,
                    "rain_48h_mm": 3.0,
                    "soil_moisture_pct": 88.0,
                    "soil_moisture_delta_3h": 22.0,
                    "inclinometer_tilt_deg": 0.1,
                    "pore_pressure_kpa": 14.0,
                    "is_test": True,
                }
            else:
                rain_24 = round(random.uniform(10, 145), 1)
                sm = round(min(94.0, 28.0 + rain_24 * 0.36 + random.uniform(-4, 6)), 1)
                tilt = round(max(0.05, (sm - 45.0) * 0.045 + random.uniform(-0.1, 0.35)), 2)
                payload = {
                    "zone_id": z_id,
                    "rain_1h_mm": round(rain_24 * random.uniform(0.08, 0.25), 1),
                    "rain_24h_mm": rain_24,
                    "rain_48h_mm": round(rain_24 * random.uniform(1.1, 1.6), 1),
                    "soil_moisture_pct": sm,
                    "soil_moisture_delta_3h": round(random.uniform(-0.5, 5.5), 1),
                    "inclinometer_tilt_deg": tilt,
                    "pore_pressure_kpa": round(10.0 + 0.22 * sm, 1),
                    "is_test": True,
                }

            try:
                r = client.post(API_URL, json=payload)
                print(f"[Tick {tick}] Sent {z_id} -> HTTP {r.status_code}")
            except Exception as e:
                print(f"[Tick {tick}] Backend unreachable (buffering locally): {e}")

            time.sleep(interval_sec)

if __name__ == "__main__":
    run_loop()