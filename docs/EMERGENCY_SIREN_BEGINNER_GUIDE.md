# Emergency Siren and Alert Guide

This guide explains how to run, understand, and check the eight emergency warning features in this repository. The code is prepared on branch `codex/emergency-siren-complete`. It has not been merged or deployed. Follow the local setup first; wait for explicit approval before connecting this branch to a live Render service.

## Page 1 — What the system does

The website can read rain and ground-tilt sensor values, compare them with alert thresholds, and save a warning when the reading is high or critical. A control-room operator must verify a real alert before the browser sounds the emergency siren. The warning shows the corridor, nearby locations, district, state, and coordinates. The page can also speak the warning aloud.

The separate **Test siren** button records a clearly marked test event and plays a short sound check. Test events cannot be verified, dispatched, or silenced through operational alert actions. The control-room token protects alert creation, verification, silence, and threshold changes.

The app does not connect to a physical siren, SMS provider, government warning network, or public address system. It cannot warn anyone whose browser is closed. Treat it as a software prototype and keep following official disaster-management instructions.

## Page 2 — Where the project is

The project folder is `work/ner-landslide-ews` in the Codex workspace. When working in VS Code, open that folder with **File → Open Folder**. In File Explorer, open the folder and choose **Open with Code** if that option is available.

The web page is in `frontend/index.html`; its siren, popup, speech, and browser sound behavior is in `frontend/siren.js`. The server and its web API are in `backend/app/main.py`. Automated checks are in `backend/tests/test_alerts.py`. `Dockerfile` tells Render how to package and start the app. `.gitignore` keeps the local Python environment and SQLite database out of Git.

You can see the current branch in VS Code’s Source Control panel or in the terminal with `git status --short --branch`. It should say `codex/emergency-siren-complete`. Do not switch to `main` to make these changes.

## Page 3 — What you need before starting

Install Python 3.11 or a compatible newer version, Git, and Visual Studio Code. Python 3.11 matches the Docker image used by this project. Open **Terminal → New Terminal** in VS Code. The commands below use PowerShell, which is the usual Windows terminal in VS Code.

If you have not downloaded the repository, use:

```powershell
git clone https://github.com/tchandrakanthreddy777/ner-landslide-ews.git
cd ner-landslide-ews
```

In this workspace it has already been downloaded in `work/ner-landslide-ews`. Do not clone it again into the nested project folder. If you use Git Bash instead, the same `git clone` and `cd` commands work with forward slashes in paths.

For a real incident, use approved sensors and verified location information. Demo readings and sample locations are for learning and must not be treated as live warnings.

## Page 4 — Create your local Python environment

In the VS Code terminal, move into the project folder. If you opened the project itself in VS Code, you are already there. Then create a private environment and install the project packages:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r backend/requirements.txt
```

If PowerShell blocks environment activation, use this command for the current terminal only, then activate again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

In Git Bash, create the environment with `py -3.11 -m venv .venv`, activate it with `source .venv/Scripts/activate`, then run the same `pip install` command. You only need to install these packages once per environment.

## Page 5 — Set the private control-room token

The server refuses control-room actions until `ALERT_CONTROL_TOKEN` is set. Make a long, private value and do not put it in a source file or commit it to Git. In PowerShell, one way to generate a token is:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Copy the result somewhere private. Set it in the terminal that will run the server:

```powershell
$env:ALERT_CONTROL_TOKEN = "paste-your-private-token-here"
$env:DATABASE_PATH = "backend/data/ews.sqlite3"
```

In Git Bash, use `export ALERT_CONTROL_TOKEN='paste-your-private-token-here'` and `export DATABASE_PATH='backend/data/ews.sqlite3'`. The value is only available in that terminal session. On Render, set it in the service’s private environment variables instead.

## Page 6 — Start the website on your computer

From the project folder, with the virtual environment active and the token set, run:

```powershell
uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

Keep that terminal open. Open a browser and visit `http://127.0.0.1:8000`. The dashboard loads the map and alert panel from your own computer. The API health check is `http://127.0.0.1:8000/api/v1/health`; it should return a small JSON response with `status` set to `ok`.

To stop the local server, click inside the terminal and press **Ctrl+C**. If port 8000 is already in use, stop the other server or change the command’s port and visit that matching address. The SQLite database is saved at the path in `DATABASE_PATH`.

## Page 7 — How automatic alert thresholds work

The default high thresholds are 60 mm rainfall and 4 degrees of tilt. The default critical thresholds are 100 mm rainfall and 8 degrees of tilt. A reading that reaches a critical threshold becomes `CRITICAL`; otherwise, a reading that reaches a high threshold becomes `HIGH`. Lower readings can be marked moderate or low.

The API accepts both the dashboard’s shorter field names and sensor fields such as `rain_24h_mm` and `inclinometer_tilt_deg`. The telemetry route is `POST /api/v1/telemetry`. A reading marked `is_test: true` is scored for the test response, but it does not change live zone values or create an operational alert.

Read current settings at `GET /api/v1/alerts/thresholds`. An authorized operator can save new settings through `PUT /api/v1/alerts/thresholds`. Critical values must be greater than the matching high values. The saved settings are stored in SQLite and survive a restart when the database file is on persistent storage.

## Page 8 — Try a real sensor-based alert locally

In the dashboard, use the selected zone’s rainfall and tilt boxes and choose **Push Sensor Telemetry & Evaluate Risk**. For a safe local demonstration, enter rainfall `110` and tilt `1`. The default critical rainfall threshold is 100 mm, so the server records a critical alert. The alert starts as **ACTIVE** and **unverified**.

An alert is not sounded as an emergency until an authorized operator verifies it. Enter the same private token in the control-room token field and select **Verify & Dispatch** for that alert. The browser checks for verified critical alerts every five seconds. The popup and spoken warning appear when a newly verified critical alert is detected.

You may also inspect `GET /api/v1/alerts` in a browser. The JSON record includes its ID, risk, verification state, test flag, location, creation time, and event history. The interface is a demo and does not send a real evacuation message outside the website.

## Page 9 — How the separate test siren works

First enter the same control-room token in the siren panel. Select **Enable sound** once; browsers require a click before they allow audio. Then select **Test siren**. The app sends a request to `POST /api/v1/alerts/test`, stores a test-only history record, and plays a short local tone.

The record has `is_test: true` and a message marked `[TEST]`. It exists so you can confirm that the browser audio and history are working. It does not become a real emergency and cannot be verified or dispatched. The stress simulator at `POST /api/v1/simulate` also creates test-only records.

If the browser remains silent, check the operating-system volume, the browser tab’s sound setting, and whether the page has permission to play sound. Try a supported desktop browser. Close the popup or stop the test after the sound check.

## Page 10 — Popup, voice, and location details

After a new verified critical alert appears, the page opens a large red emergency popup. It displays the alert’s zone, affected locations, district, state, coordinates, and warning message. The siren panel also shows the alert status and offers the sound controls.

The browser’s built-in speech feature reads the warning. The voice is generated in the browser and may sound different on different computers. A browser may have no speech voice installed, may block audio, or may require a user interaction first. These browser limits do not change the alert record on the server.

The affected-place list is sample project data. Replace it with a verified, maintained list before any real operational use. A location name or map marker in this learning project is not proof that residents have received a warning.

## Page 11 — Silence and verification controls

Silencing an alert requires the private control-room token. Enter the token in the siren panel and click **Stop / silence**. The server records a `SILENCE` action and timestamp. That stops the browser siren monitor for that dispatched alert; it does not delete the alert from history or resolve the underlying landslide risk.

The alert list’s **Verify & Dispatch** action also requires the token. A missing or incorrect token is rejected. Test alerts are rejected even when the correct token is supplied. Resolve or close actions are available through the alert action API and are likewise protected.

This version uses a shared secret, not named accounts or separate roles. Give it only to the people authorized to control the demo. For an operational service, replace the shared token with organization-managed identity, role checks, audit retention, and a reviewed incident procedure.

## Page 12 — Alert history and data storage

Every alert receives a unique ID, a UTC creation timestamp, and a history entry. Verification and later actions add more timestamped entries. Alerts and citizen reports are written to a local SQLite file so they survive server restarts when that file remains available.

The default file is `backend/data/ews.sqlite3`; `.gitignore` excludes it so private operational data is not accidentally added to Git. Set `DATABASE_PATH` to a different file if needed. Keep the database backed up and restrict access to the computer or disk that contains it.

On a hosting service, a normal local filesystem may be temporary. Use a mounted persistent disk or move the data to a managed database before expecting alert history to survive deployments. Never use a sample test database as a live incident record.

## Page 13 — Run the automated checks

Keep the server terminal available and open a second terminal in the project folder. Activate `.venv` if needed. Run:

```powershell
python -m unittest discover -s backend/tests -v
```

The checks cover automatic threshold alerts, timestamped history, test alert isolation, rejection of test dispatch, control-token requirements, threshold updates, and persistence. A successful run ends with `OK` and the number of tests.

The browser file can be syntax-checked with Node.js if it is installed:

```powershell
node --check frontend/siren.js
```

If a check fails, read the first error line and note which test failed. Do not deploy while checks are failing. The test database is created in the system temporary folder and is separate from the dashboard’s data file.

## Page 14 — Which files changed

`backend/app/main.py` adds SQLite persistence, configurable thresholds, authorization checks, event timestamps, location details, and the test-only endpoint behavior. `frontend/siren.js` provides the red popup, browser speech, local siren tone, separate test action, token entry, and protected silence request.

`frontend/index.html` shows the token field and timestamped location details, hides verification for test alerts, and sends the token for authorized operations. `backend/tests/test_alerts.py` contains the automated safety and feature checks. `.gitignore` excludes the virtual environment, Python cache files, and SQLite database files from Git.

`Dockerfile` now listens on Render’s `PORT` setting when one is supplied, while using port 8000 locally by default. This lets Render route web traffic to the container. Existing simulator and dashboard behavior remains available.

## Page 15 — Git Bash commands for the feature branch

In Git Bash, use `cd` to enter `work/ner-landslide-ews`, then check the branch and changed files:

```bash
git status --short --branch
git diff --check
git diff
```

The branch name should be `codex/emergency-siren-complete`. `git diff` lets you review the actual edits before sharing them. Keep the generated SQLite database, `.venv`, private token, and any real sensor credentials out of the commit.

To create a local commit after reviewing, run `git add .gitignore Dockerfile backend/app/main.py backend/tests/test_alerts.py frontend/index.html frontend/siren.js docs/EMERGENCY_SIREN_BEGINNER_GUIDE.md` and then `git commit -m "Add protected emergency alert workflow"`. A local commit does not merge the branch or deploy it.

## Page 16 — VS Code review checklist

Open **Source Control** in VS Code and check that the listed files match the guide. Select each changed file to review its diff. Pay special attention to the rule that `is_test: true` does not produce an operational alert and that the verification and silence endpoints check the control token.

Run the automated checks again after your own edits. In the dashboard, try the test siren first. Confirm that it appears in history as a test. Then try a high rainfall sensor reading, verify it with the token, and check the popup and speech. Finally, silence it and confirm that the record remains in history.

Do not add a real token to a JavaScript file, HTML page, screenshot, or public GitHub comment. If a token is accidentally shared, replace it immediately in the server settings.

## Page 17 — Prepare Render settings without deploying

The repository has a Dockerfile at its root. In the Render dashboard, the service settings should use this repository, the intended branch, and **Docker** as the runtime. The Dockerfile supplies the build and start instructions. The server uses Render’s `PORT` environment value and reports health at `/api/v1/health`.

Before any live deployment, configure `ALERT_CONTROL_TOKEN` as a private environment variable. Configure `DATABASE_PATH=/var/data/ews.sqlite3` and attach a persistent disk mounted at `/var/data`; otherwise SQLite history can disappear on a rebuild. You can set custom threshold environment values such as `ALERT_HIGH_RAIN_MM`, `ALERT_CRITICAL_RAIN_MM`, `ALERT_HIGH_TILT_DEG`, and `ALERT_CRITICAL_TILT_DEG`.

Do not click **Deploy**, **Manual Deploy**, or enable a branch that automatically deploys until the user has explicitly approved deployment. A push can trigger an automatic deploy if Render is watching that branch.

## Page 18 — Deploy to Render after explicit approval

After approval, confirm which Render service and branch should receive this work. Check the service’s automatic deploy setting before pushing. If approved, connect the intended GitHub branch in Render, select the Docker runtime, add the private token and database settings, and attach the persistent disk. Set the health-check path to `/api/v1/health`.

Then start the approved deploy from Render and watch the deploy log. The service should start without an import error and Render should detect the web server port. When it is live, open the service URL, check `/api/v1/health`, and test the siren using the token. Confirm the warning, test-only flag, timestamp, and persistence after a restart.

Render documents Docker builds and persistent disks at [Docker on Render](https://render.com/docs/docker), [Persistent Disks](https://render.com/docs/disks), and [Web Services](https://render.com/docs/web-services). Review current service pricing and disk limits before selecting a plan.

## Page 19 — Troubleshooting and safe next steps

**The page does not open:** confirm the server terminal is still running and use `http://127.0.0.1:8000`. **Control actions fail:** set `ALERT_CONTROL_TOKEN` in the server terminal, restart the server, and enter the exact same value in the page. **No sound:** enable sound with a click and check browser and computer volume. **History disappears after deployment:** confirm the SQLite file is under the mounted persistent disk path.

**A test alert appears:** that is expected, but it must show `is_test: true` and must not offer verification. **No popup appears:** only a newly verified critical non-test alert opens it; an unverified alert must first be approved by an operator. **A threshold change disappears:** confirm that the same persistent SQLite file is being used and that environment variables are not overriding the saved value.

Before operational use, add real identity and role management, secure sensor authentication, verified geographic boundaries, alert delivery channels, audit and backup policies, monitoring, accessibility and device tests, and approval from the responsible emergency-management authority. This sample browser siren is not a certified public warning system.
