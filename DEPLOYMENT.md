# Automatic alerts, messaging, and offline use

## How an automatic alert is created

The dashboard refreshes the alert list every five seconds while it is open. A new non-test sensor alert also appears as a prominent banner. The **Create test alert** button is only a demonstration; it cannot trigger SMS, email, or emergency webhooks.

The current prototype threshold rules use incoming sensor telemetry. Send `rain_24h_mm` for the rainfall rule; if that field is omitted, `rainfall_mm` is treated as the aggregate amount. `rain_1h_mm` alone does not trip the daily rainfall rule.

- **HIGH:** 24-hour rainfall is at least 60 mm, or ground tilt is at least 4 degrees.
- **CRITICAL:** 24-hour rainfall is at least 100 mm, or ground tilt is at least 8 degrees.
- Repeated readings at the same level are grouped for 15 minutes. An escalation from HIGH to CRITICAL creates a new alert.

No sensor network is connected by this code alone. A device or trusted gateway must POST readings to `/api/v1/telemetry` (or `/api/v1/sensors/update`) with its `sensor_id`, `zone_id`, measurements, `is_test: false`, and the `X-Sensor-Token` header. The sensor token must be configured in Render before operational readings are accepted. Simulator and dashboard test readings are marked `is_test: true` and never create operational alerts.

Example request body (send the sensor token in an HTTP header, never in the body):

```json
{
  "zone_id": "NER-ML-01",
  "sensor_id": "slope-node-01",
  "rain_1h_mm": 8.5,
  "rain_24h_mm": 72.0,
  "rain_48h_mm": 110.0,
  "soil_moisture_pct": 81.0,
  "soil_moisture_delta_3h": 4.2,
  "inclinometer_tilt_deg": 4.3,
  "pore_pressure_kpa": 28.0,
  "is_test": false
}
```

The measurement rules are prototype defaults, not locally validated safety thresholds. Have a qualified geotechnical/disaster-management team set baselines, device placement, alert thresholds, escalation, and operating procedures before relying on this for public safety.

## Configure Twilio SMS and SMTP email in Render

Add these variables to the web service's environment settings. Add credentials only in Render's secret environment-variable form, never in this repository or chat.

| Variable | Value |
| --- | --- |
| `TWILIO_ACCOUNT_SID` | Twilio account SID |
| `TWILIO_AUTH_TOKEN` | Twilio auth token (secret) |
| `TWILIO_FROM_NUMBER` | SMS-enabled Twilio sender in E.164 format |
| `ALERT_SMS_TO` | Approved recipient numbers, comma-separated, E.164 format |
| `SMTP_HOST` | Your mail provider's SMTP host |
| `SMTP_PORT` | `587` for STARTTLS or `465` for implicit TLS |
| `SMTP_USERNAME` | SMTP account username, if required |
| `SMTP_PASSWORD` | SMTP app password or credential (secret) |
| `SMTP_FROM` | Sender address permitted by the SMTP account |
| `ALERT_EMAIL_TO` | Approved recipient addresses, comma-separated |
| `ALERT_AUTO_NOTIFY` | Set to `true` to send SMS/email for new authenticated HIGH/CRITICAL sensor alerts |
| `SENSOR_INGEST_TOKEN` | Long random secret shared with authorized sensor gateways only |
| `OPERATOR_API_TOKEN` | Long random secret for operator actions; enter it in the dashboard's password field |

After adding environment values, redeploy the Render service. The dashboard reports whether SMS/email are configured. Twilio's Messages API uses authenticated requests to create outbound messages; see [Twilio Messages resource](https://www.twilio.com/docs/messaging/api/message-resource). If automatic delivery is disabled, verifying an alert sends configured SMS/email once. If automatic delivery is enabled, verification retries only channels that were not accepted previously.

An emergency agency integration is separate. Add `EMERGENCY_WEBHOOK_URL` and, if required by that agency, `EMERGENCY_WEBHOOK_TOKEN` only after the agency gives you an approved endpoint and protocol. The app sends this webhook only after an operator verifies an alert. It does not call public emergency numbers or dispatch services on its own.

## Monitor damage at a particular place

Select the nearest configured zone. Install and identify sensors at the slope: a rain gauge, soil-moisture sensor, inclinometer, and pore-pressure sensor are the current supported inputs. Send regular readings with the same zone ID and a unique sensor ID. The dashboard shows the newest reading and time, plots past recorded risk, and places GPS citizen reports and active alerts on the map. Field staff can attach a timestamped GPS/photo report and an operator can mark it verified or rejected.

This gives an observed monitoring trail; it does not prove that a landslide has occurred. The current map does not have official village/road exposure data, satellite change detection, or connected instruments. A trained person must inspect and verify reports. Telemetry and report records/photos are currently stored in server memory and are lost when the service restarts; add persistent database/object storage before operational use.

## Use the site offline

1. Open the Render site once while connected. Wait for it to finish loading, then reload it once so the service worker can cache the app shell and Leaflet map library.
2. Optionally choose **Install for offline use** in the dashboard, or use the browser's **Install app / Add to Home Screen** menu.
3. Open the installed app or revisit the site while offline. It can show the last cached zones/alerts and save new citizen reports (including photos and GPS, if granted) to this browser's IndexedDB queue.
4. When the device is online again, open the app. Queued reports upload automatically; if upload fails, they stay queued and retry on the next connection.

Offline mode cannot receive new server sensor readings, compute fresh server-side model predictions, send SMS/email, fetch weather, or load map tiles that the device has not already cached. It cannot raise an alert while the backend/sensors are unreachable. Background sync support varies by browser, so queued reports are guaranteed to retry when the app is open and connected, not when it is closed. The service-worker cache and queued reports are specific to that device/browser; do not clear site data before sync completes.

