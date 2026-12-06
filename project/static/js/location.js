/* "Where am I?": checks a position (the phone's GPS, or a spot clicked on the map) against the scenario's hazards (Q8).
 * The server answers safe / caution / danger / no radio contact / outside the map; "Track me" repeats the check as you move.
 * mission.js calls Location.init() once the map exists and uses the returned ``check`` for its "Check this spot" popup button.
 */
(function () {
  'use strict';
  const { api, esc } = window.Tether;

  function init({ map, scenarioId, pin }) {
    const STATUS = {
      safe: ['success', 'Safe'], caution: ['warning', 'Caution'], danger: ['danger', 'Danger'],
      no_contact: ['secondary', 'No radio contact'], outside: ['dark', 'Outside this map'],
    };
    const youLayer = L.layerGroup().addTo(map);
    const locationBox = document.getElementById('location-result');
    const locateBtn = document.getElementById('locate-btn');
    const trackBtn = document.getElementById('track-btn');
    let watchId = null;
    let lastStatus = null;
    let lastCheck = 0;

    /** Ask PostGIS about one position (the geofence query), then draw "You" and the answer. */
    async function checkLocation(lat, lng, accuracyM) {
      let timing = '';
      const r = await api(`/api/scenarios/${scenarioId}/location-check/?lng=${lng}&lat=${lat}`, { onTiming: (t) => { timing = window.Tether.timingLabel(t); } });
      youLayer.clearLayers();
      if (accuracyM) L.circle([lat, lng], { radius: accuracyM, color: '#0072b2', weight: 1, fillOpacity: 0.08, interactive: false }).addTo(youLayer);
      L.marker([lat, lng], { icon: pin('pin-you', 'You'), title: 'Your position', zIndexOffset: 800, keyboard: false }).addTo(youLayer);
      const [colour, label] = STATUS[r.status];
      const hazard = r.nearest_hazard_m === null ? 'none' : `${r.nearest_hazard_m} m${r.nearest_hazard_direction ? ' ' + esc(r.nearest_hazard_direction) : ''}`;
      const route = r.distance_to_route_m === null ? 'no route yet' : `${r.distance_to_route_m} m away, ${r.route_progress_pct}% along it`;
      locationBox.classList.remove('text-secondary');
      locationBox.innerHTML =
        `<span class="badge text-bg-${colour}">${label}</span> ${esc(r.reason)}` +
        `<dl class="row g-0 mb-0 mt-2"><dt class="col-5 fw-normal text-secondary">To base</dt><dd class="col-7 mb-0">${r.distance_to_base_m} m</dd>` +
        `<dt class="col-5 fw-normal text-secondary">Nearest hazard</dt><dd class="col-7 mb-0">${hazard}</dd>` +
        `<dt class="col-5 fw-normal text-secondary">Radio range</dt><dd class="col-7 mb-0">${r.in_comm_range ? 'in range' : 'out of range'}</dd>` +
        `<dt class="col-5 fw-normal text-secondary">Rover route</dt><dd class="col-7 mb-0">${route}</dd></dl>` +
        (timing ? `<div class="text-secondary mt-2">Answered in ${timing}</div>` : '');
      // While tracking, buzz the phone when the situation gets worse.
      if (watchId !== null && r.status !== lastStatus && (r.status === 'danger' || r.status === 'caution') && navigator.vibrate) {
        navigator.vibrate([200, 100, 200]);
      }
      lastStatus = r.status;
      return r;
    }

    const gpsMessages = {
      1: 'Location permission was denied. Allow it for this site in the browser settings.',
      2: 'Your position is not available right now.',
      3: 'Timed out waiting for a GPS position.',
    };
    function gpsReady() {
      let problem = '';
      if (!('geolocation' in navigator)) problem = 'This browser has no location support.';
      else if (!window.isSecureContext) problem = 'Location needs HTTPS (or localhost). Open the HTTPS address of this app.';
      if (problem) locationBox.textContent = problem;
      return !problem;
    }
    async function reportPosition(pos) {
      try { return await checkLocation(pos.coords.latitude, pos.coords.longitude, pos.coords.accuracy); }
      catch (err) { locationBox.textContent = err.message; return null; }
    }

    locateBtn.addEventListener('click', () => {
      if (!gpsReady()) return;
      locateBtn.disabled = true;
      navigator.geolocation.getCurrentPosition(async (pos) => {
        const r = await reportPosition(pos);
        locateBtn.disabled = false;
        if (r && r.status !== 'outside') map.panTo([pos.coords.latitude, pos.coords.longitude]);
      }, (err) => { locateBtn.disabled = false; locationBox.textContent = gpsMessages[err.code] || err.message; },
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 });   // a button press always takes a fresh reading
    });

    trackBtn.addEventListener('click', () => {
      if (watchId !== null) {   // second press stops tracking
        navigator.geolocation.clearWatch(watchId);
        watchId = null; lastStatus = null;
        trackBtn.textContent = 'Track me'; trackBtn.setAttribute('aria-pressed', 'false');
        return;
      }
      if (!gpsReady()) return;
      trackBtn.textContent = 'Stop tracking'; trackBtn.setAttribute('aria-pressed', 'true');
      watchId = navigator.geolocation.watchPosition((pos) => {
        if (Date.now() - lastCheck < 3000) return;   // at most one geofence query every 3 seconds
        lastCheck = Date.now();
        reportPosition(pos);
      }, (err) => { locationBox.textContent = gpsMessages[err.code] || err.message; }, { enableHighAccuracy: true, maximumAge: 2000 });
    });

    return { check: checkLocation, showMessage: (text) => { locationBox.textContent = text; } };
  }

  window.Tether.Location = { init };
})();
