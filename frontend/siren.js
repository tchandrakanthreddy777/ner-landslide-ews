(() => {
  "use strict";

  const API = "/api/v1/alerts";
  const POLL_MS = 5000;
  const seen = new Set();
  const silenced = new Set();
  let initialized = false;
  let audioContext = null;
  let oscillatorA = null;
  let oscillatorB = null;
  let sirenTimer = null;
  let activeAlert = null;
  let soundEnabled = false;

  const panel = document.createElement("aside");
  panel.id = "ner-siren-panel";
  panel.setAttribute("role", "status");
  panel.setAttribute("aria-live", "assertive");
  panel.innerHTML = `
    <style>
      #ner-siren-panel{position:fixed;right:18px;bottom:18px;z-index:3000;width:min(360px,calc(100vw - 36px));padding:14px;background:#111827;border:1px solid #475569;border-radius:14px;box-shadow:0 12px 40px #0008;color:#f8fafc;font:14px system-ui,sans-serif}
      #ner-siren-panel .siren-title{display:flex;align-items:center;gap:9px;font-weight:800;font-size:15px}
      #ner-siren-panel .siren-light{width:11px;height:11px;border-radius:50%;background:#22c55e;display:inline-block}
      #ner-siren-panel.is-alarming{border-color:#ef4444;animation:ner-siren-border 1s infinite}
      #ner-siren-panel.is-alarming .siren-light{background:#ef4444;box-shadow:0 0 14px #ef4444;animation:ner-siren-flash .7s infinite alternate}
      #ner-siren-panel .siren-detail{color:#cbd5e1;font-size:12px;margin:8px 0 11px;line-height:1.45}
      #ner-siren-panel .siren-actions{display:flex;flex-wrap:wrap;gap:7px}
      #ner-siren-panel button{border:1px solid #475569;border-radius:8px;padding:7px 10px;background:#1e293b;color:#fff;font-weight:650;cursor:pointer}
      #ner-siren-panel button:focus-visible{outline:2px solid #38bdf8;outline-offset:2px}
      #ner-siren-panel .siren-enable{background:#075985;border-color:#0ea5e9}
      #ner-siren-panel .siren-stop{background:#991b1b;border-color:#ef4444}
      #ner-siren-panel .siren-token{width:100%;margin:0 0 8px}
      #ner-emergency-popup{position:fixed;inset:0;z-index:2999;display:grid;place-items:center;background:#3b0000d9;padding:18px;font:16px system-ui,sans-serif;color:#fff}
      #ner-emergency-popup[hidden]{display:none}
      #ner-emergency-popup .popup-card{width:min(720px,100%);padding:28px;border:4px solid #fff;border-radius:18px;background:#b91c1c;box-shadow:0 0 60px #ef4444aa;text-align:center;animation:ner-siren-border 1s infinite}
      #ner-emergency-popup h2{font-size:clamp(28px,6vw,54px);line-height:1.05;margin:0 0 14px}
      #ner-emergency-popup p{margin:8px 0;font-size:clamp(16px,2.6vw,22px)}
      #ner-emergency-popup button{margin-top:18px;padding:10px 18px;border:0;border-radius:8px;background:#fff;color:#7f1d1d;font-weight:800;cursor:pointer}
      @keyframes ner-siren-flash{to{opacity:.25}}
      @keyframes ner-siren-border{50%{box-shadow:0 0 22px #ef444455}}
      @media(prefers-reduced-motion:reduce){#ner-siren-panel.is-alarming,#ner-siren-panel .siren-light{animation:none}}
    </style>
    <div class="siren-title"><span class="siren-light"></span><span id="ner-siren-title">Emergency audio: disabled</span></div>
    <div class="siren-detail" id="ner-siren-detail">Enable sound once in this browser to hear a siren for new verified-by-system CRITICAL alerts. Test mode never creates a real emergency.</div>
    <input class="siren-token" id="ner-siren-token" type="password" autocomplete="off" placeholder="Control room token (required for actions)" aria-label="Control room token" />
    <div class="siren-actions">
      <button type="button" class="siren-enable" id="ner-siren-enable">Enable sound</button>
      <button type="button" id="ner-siren-test">Test siren</button>
      <button type="button" class="siren-stop" id="ner-siren-stop">Stop / silence</button>
    </div>`;
  document.body.appendChild(panel);

  const emergencyPopup = document.createElement("div");
  emergencyPopup.id = "ner-emergency-popup";
  emergencyPopup.hidden = true;
  emergencyPopup.setAttribute("role", "alertdialog");
  emergencyPopup.setAttribute("aria-modal", "true");
  emergencyPopup.innerHTML = `<div class="popup-card"><h2>LANDSLIDE EMERGENCY WARNING</h2><p id="ner-popup-location"></p><p id="ner-popup-message"></p><button type="button" id="ner-popup-close">Acknowledge popup</button></div>`;
  document.body.appendChild(emergencyPopup);
  const tokenInput = panel.querySelector("#ner-siren-token");
  tokenInput.value = sessionStorage.getItem("nerAlertControlToken") || "";

  function controlToken() {
    const token = tokenInput.value.trim();
    if (token) {
      sessionStorage.setItem("nerAlertControlToken", token);
      const dashboardToken = document.getElementById("alertControlToken");
      if (dashboardToken) dashboardToken.value = token;
    }
    return token;
  }

  async function authorizedAction(alert, action) {
    const token = controlToken();
    if (!token) throw new Error("Enter the control room token first.");
    const response = await fetch(`${API}/${encodeURIComponent(alert.alert_id)}/action`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Alert-Control-Token": token },
      body: JSON.stringify({ action })
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || `HTTP ${response.status}`);
    return body;
  }

  function showEmergency(alert) {
    const villages = Array.isArray(alert.affected_locations) ? alert.affected_locations.join(", ") : "";
    const location = [alert.zone_name || alert.zone_id, villages ? `Affected villages/locations: ${villages}` : "", alert.district, alert.state, `${alert.lat}, ${alert.lon}`].filter(Boolean).join(" • ");
    emergencyPopup.querySelector("#ner-popup-location").textContent = `Affected location: ${location}`;
    emergencyPopup.querySelector("#ner-popup-message").textContent = alert.message || "Move away from unstable slopes and follow official local instructions.";
    emergencyPopup.hidden = false;
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
      const speech = new SpeechSynthesisUtterance(`Emergency landslide warning. ${location}. ${alert.message || "Move away from unstable slopes and follow official local instructions."}`);
      speech.rate = 0.95;
      window.speechSynthesis.speak(speech);
    }
  }

  const title = panel.querySelector("#ner-siren-title");
  const detail = panel.querySelector("#ner-siren-detail");
  const enableButton = panel.querySelector("#ner-siren-enable");

  function setStatus(message, alarming = false) {
    title.textContent = message;
    panel.classList.toggle("is-alarming", alarming);
  }

  function startTone(durationMs) {
    if (!audioContext || audioContext.state !== "running") return;
    stopTone();
    const gain = audioContext.createGain();
    gain.gain.value = 0.0001;
    gain.connect(audioContext.destination);
    oscillatorA = audioContext.createOscillator();
    oscillatorB = audioContext.createOscillator();
    oscillatorA.type = "sine";
    oscillatorB.type = "sine";
    oscillatorA.frequency.value = 740;
    oscillatorB.frequency.value = 980;
    oscillatorA.connect(gain);
    oscillatorB.connect(gain);
    const now = audioContext.currentTime;
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.linearRampToValueAtTime(0.07, now + 0.06);
    oscillatorA.start(now);
    oscillatorB.start(now);
    oscillatorA.frequency.setValueAtTime(740, now);
    oscillatorA.frequency.setValueAtTime(980, now + 0.45);
    oscillatorA.frequency.setValueAtTime(740, now + 0.9);
    if (durationMs) {
      gain.gain.setValueAtTime(0.07, now + Math.max(0.1, durationMs / 1000 - 0.08));
      gain.gain.linearRampToValueAtTime(0.0001, now + durationMs / 1000);
      oscillatorA.stop(now + durationMs / 1000 + 0.02);
      oscillatorB.stop(now + durationMs / 1000 + 0.02);
      setTimeout(() => { try { gain.disconnect(); } catch (_) {} }, durationMs + 100);
    }
  }

  function stopTone() {
    if (oscillatorA) { try { oscillatorA.stop(); } catch (_) {} oscillatorA = null; }
    if (oscillatorB) { try { oscillatorB.stop(); } catch (_) {} oscillatorB = null; }
  }

  function stopSiren(silenceCurrent = true) {
    if (sirenTimer) { clearInterval(sirenTimer); sirenTimer = null; }
    stopTone();
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    panel.classList.remove("is-alarming");
    if (silenceCurrent && activeAlert) silenced.add(activeAlert.alert_id);
    if (activeAlert) {
      detail.textContent = "Siren silenced locally. The alert remains active in the control room until an authorized operator resolves it.";
      setStatus("CRITICAL alert — siren silenced", false);
    } else {
      setStatus(soundEnabled ? "Emergency audio: enabled" : "Emergency audio: disabled", false);
    }
  }

  function startSiren(alert, isTest = false) {
    activeAlert = alert || activeAlert;
    if (!soundEnabled || !audioContext || audioContext.state !== "running") {
      setStatus("CRITICAL alert — enable sound", true);
      return;
    }
    if (sirenTimer) return;
    const label = isTest ? "Siren test running" : "CRITICAL LANDSLIDE ALERT";
    setStatus(label, true);
    detail.textContent = isTest
      ? "This is an audio test only. No public warning or emergency alert has been sent."
      : `${alert.zone_id || "Unknown zone"} • ${alert.district || ""}, ${alert.state || ""}. Follow official local disaster-management instructions.`;
    startTone();
    sirenTimer = setInterval(() => {
      stopTone();
      startTone();
    }, 1250);
  }

  async function enableSound() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) throw new Error("Web Audio is not supported by this browser.");
      audioContext = audioContext || new AudioCtx();
      await audioContext.resume();
      soundEnabled = audioContext.state === "running";
      enableButton.textContent = soundEnabled ? "Sound enabled ✓" : "Enable sound";
      if (!soundEnabled) throw new Error("Browser did not enable audio.");
      if (activeAlert && !silenced.has(activeAlert.alert_id)) startSiren(activeAlert);
      else setStatus("Emergency audio: enabled", false);
    } catch (error) {
      detail.textContent = error.message + " Check browser sound settings and try again.";
    }
  }

  async function pollAlerts() {
    try {
      const response = await fetch(API, { cache: "no-store" });
      if (!response.ok) throw new Error("Alert API returned HTTP " + response.status);
      const alerts = await response.json();
      if (!Array.isArray(alerts)) throw new Error("Unexpected alert response.");
      const critical = alerts.filter(alert =>
        String(alert.risk_level || "").toUpperCase() === "CRITICAL" &&
        String(alert.status || "").toUpperCase() === "DISPATCHED" &&
        alert.verified === true &&
        alert.is_test !== true
      );
      if (activeAlert && !activeAlert.is_test && activeAlert.status === "DISPATCHED") {
        const current = alerts.find(alert => alert.alert_id === activeAlert.alert_id);
        if (!current || String(current.status || "").toUpperCase() !== "DISPATCHED") {
          activeAlert = current || activeAlert;
          silenced.add(activeAlert.alert_id);
          stopSiren(false);
        }
      }
      if (!initialized) {
        alerts.forEach(alert => seen.add(alert.alert_id));
        initialized = true;
      } else {
        const fresh = critical.find(alert => alert.alert_id && !seen.has(alert.alert_id));
        alerts.forEach(alert => { if (alert.alert_id) seen.add(alert.alert_id); });
        if (fresh) {
          activeAlert = fresh;
          showEmergency(fresh);
          if (!silenced.has(fresh.alert_id)) {
            setStatus("NEW CRITICAL ALERT", true);
            detail.textContent = `${fresh.zone_id || "Unknown zone"} • ${fresh.district || ""}, ${fresh.state || ""}. ${soundEnabled ? "Audible warning started." : "Click Enable sound to hear the warning."}`;
            if (soundEnabled) startSiren(fresh);
          }
        }
      }
      if (!activeAlert && !critical.length) {
        setStatus(soundEnabled ? "Monitoring alerts • Audio enabled" : "Monitoring alerts • Audio disabled", false);
        detail.textContent = "No active CRITICAL alert detected. Alert checks run every 5 seconds while this page is open.";
      } else if (!activeAlert && critical.length) {
        activeAlert = critical[0];
        showEmergency(activeAlert);
        setStatus("CRITICAL alert is active", true);
        detail.textContent = "A critical alert already exists. Enable sound if an audible warning is required.";
      }
    } catch (error) {
      setStatus("Alert connection unavailable", false);
      detail.textContent = error.message + " Siren monitoring will retry automatically.";
    }
  }

  panel.querySelector("#ner-siren-enable").addEventListener("click", enableSound);
  panel.querySelector("#ner-siren-test").addEventListener("click", async () => {
    await enableSound();
    if (soundEnabled) {
      try {
        const response = await fetch(`${API}/test`, {
          method: "POST",
          headers: { "X-Alert-Control-Token": controlToken() }
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || `HTTP ${response.status}`);
        startSiren({ zone_id: "LOCAL TEST" }, true);
      } catch (error) {
        detail.textContent = `Test was not recorded: ${error.message}`;
        return;
      }
      setTimeout(() => {
        if (sirenTimer) stopSiren(false);
        if (!activeAlert) setStatus("Emergency audio: enabled", false);
      }, 4000);
    }
  });
  panel.querySelector("#ner-siren-stop").addEventListener("click", async () => {
    if (activeAlert && !activeAlert.is_test) {
      try {
        await authorizedAction(activeAlert, "SILENCE");
      } catch (error) {
        detail.textContent = `Cannot silence alert: ${error.message}`;
        return;
      }
    }
    stopSiren(true);
  });
  emergencyPopup.querySelector("#ner-popup-close").addEventListener("click", () => { emergencyPopup.hidden = true; });

  pollAlerts();
  setInterval(pollAlerts, POLL_MS);
})();
