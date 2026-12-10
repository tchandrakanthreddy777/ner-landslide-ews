import os
import tempfile
import unittest

os.environ["DATABASE_PATH"] = os.path.join(tempfile.gettempdir(), "ner-ews-test.sqlite3")
os.environ["ALERT_CONTROL_TOKEN"] = "test-control-token"

from fastapi import HTTPException
from backend.app import main as api


class EmergencyAlertTests(unittest.TestCase):
    def setUp(self):
        api.ALERTS_DB.clear()
        api.REPORTS_DB.clear()
        api._save_records("alerts", api.ALERTS_DB)
        api._save_records("reports", api.REPORTS_DB)
        api.THRESHOLD_OVERRIDE = {}
        api._save_threshold_overrides({})
        for name in ("ALERT_HIGH_RAIN_MM", "ALERT_CRITICAL_RAIN_MM", "ALERT_HIGH_TILT_DEG", "ALERT_CRITICAL_TILT_DEG"):
            os.environ.pop(name, None)
        self.headers = {"X-Alert-Control-Token": "test-control-token"}

    def test_high_sensor_reading_creates_timestamped_operational_alert(self):
        result = api.ingest_telemetry(api.TelemetryPayload(zone_id="NER-ML-01", rainfall_mm=110, tilt_deg=1.0))
        self.assertTrue(result["alert_created"])
        alert = result["alert"]
        self.assertEqual(alert["risk_level"], "CRITICAL")
        self.assertTrue(alert["created_at"])
        self.assertEqual(alert["history"][0]["event"], "CREATED")
        repeated = api.ingest_telemetry(api.TelemetryPayload(zone_id="NER-ML-01", rainfall_mm=115, tilt_deg=1.2))
        self.assertFalse(repeated["alert_created"])
        self.assertEqual(repeated["alert"]["alert_id"], alert["alert_id"])
        self.assertEqual(len(api.ALERTS_DB), 1)
        api.alert_action_route(alert["alert_id"], api.AlertActionPayload(action="SILENCE"), "test-control-token")
        still_silenced = api.ingest_telemetry(api.TelemetryPayload(zone_id="NER-ML-01", rainfall_mm=120, tilt_deg=1.0))
        self.assertFalse(still_silenced["alert_created"])
        api.alert_action_route(alert["alert_id"], api.AlertActionPayload(action="RESOLVE"), "test-control-token")
        reopened = api.ingest_telemetry(api.TelemetryPayload(zone_id="NER-ML-01", rainfall_mm=120, tilt_deg=1.0))
        self.assertTrue(reopened["alert_created"])

    def test_test_alert_is_recorded_but_cannot_be_dispatched(self):
        alert = api.trigger_test_alert(zone_id="NER-ML-01", risk_level="CRITICAL", message=None, x_alert_control_token="test-control-token")["alert"]
        alert_id = alert["alert_id"]
        self.assertTrue(alert["is_test"])
        with self.assertRaises(HTTPException) as verify:
            api.verify_and_dispatch_alert(alert_id, "test-control-token")
        self.assertEqual(verify.exception.status_code, 409)
        with self.assertRaises(HTTPException) as action:
            api.alert_action_route(alert_id, api.AlertActionPayload(action="SILENCE"), "test-control-token")
        self.assertEqual(action.exception.status_code, 409)

    def test_test_telemetry_and_simulation_never_create_operational_alerts(self):
        zone = api._find_zone("NER-ML-01")
        previous_values = (zone["risk_level"], zone["rainfall_mm"], zone["soil_moisture"])
        reading = api.ingest_telemetry(api.TelemetryPayload(zone_id="NER-ML-01", rainfall_mm=500, tilt_deg=40, is_test=True))
        self.assertFalse(reading["alert_created"])
        simulation = api.simulate_stress(api.SimulatePayload(zone_id="NER-ML-01", risk_level="CRITICAL"))
        self.assertTrue(simulation["alert"]["is_test"])
        self.assertEqual(len(api.ALERTS_DB), 1)
        self.assertEqual((zone["risk_level"], zone["rainfall_mm"], zone["soil_moisture"]), previous_values)

    def test_operational_actions_require_control_token(self):
        alert = api.trigger_alert(zone_id="NER-ML-01", risk_level="CRITICAL", district=None, state=None, lat=None, lon=None, message=None, payload=None, x_alert_control_token="test-control-token")["alert"]
        with self.assertRaises(HTTPException) as denied:
            api.verify_and_dispatch_alert(alert["alert_id"], None)
        self.assertEqual(denied.exception.status_code, 403)
        verified = api.verify_and_dispatch_alert(alert["alert_id"], "test-control-token")
        self.assertEqual(verified["alert"]["status"], "DISPATCHED")

    def test_thresholds_can_be_configured_and_history_persists(self):
        thresholds = {
            "high_rainfall_mm": 50, "critical_rainfall_mm": 90,
            "high_tilt_deg": 3, "critical_tilt_deg": 7,
        }
        configured = api.set_alert_thresholds(api.ThresholdPayload(**thresholds), "test-control-token")
        self.assertEqual(configured["critical_rainfall_mm"], 90)
        reading = api.ingest_telemetry(api.TelemetryPayload(zone_id="NER-ML-01", rainfall_mm=90, tilt_deg=0.5))
        self.assertEqual(reading["computed_risk"], "CRITICAL")
        persisted = api._load_records("alerts")
        self.assertEqual(persisted[0]["alert_id"], reading["alert"]["alert_id"])
        self.assertEqual(api._load_threshold_overrides(), thresholds)


if __name__ == "__main__":
    unittest.main()
