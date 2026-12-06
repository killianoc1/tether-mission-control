/* Emergency dispatch: the rover fleet on the map, "report an incident", and the animated rover that is sent.
 *
 * mission.js calls Dispatch.init() once the map exists and asks Dispatch.claimClick() first on every map click,
 * so "Place on map" mode can take the click instead of the usual nearest-hazards popup.
 * All spatial work (which rover is closest, the route) happens on the server: this file only draws the answer.
 */
(function () {
  'use strict';
  const { api, esc, TYPE_META } = window.Tether;

  // One colour and letter per kind of rover.  The letter is also the text on the map pin, so colour is never the only cue.
  const SPECIALTY = {
    general: { letter: 'G', colour: '#8a99a6', label: 'General purpose' },
    water: { letter: 'W', colour: '#2f8fd8', label: 'Water rescue' },
    fire: { letter: 'F', colour: '#e0602a', label: 'Fire response' },
    hazmat: { letter: 'H', colour: '#b89600', label: 'Hazmat' },
    rescue: { letter: 'R', colour: '#8a6bc9', label: 'Search and rescue' },
  };
  const STEP_MS = 200;   // time per grid cell while the rover drives, before the replay speed is applied
  const reducedMotion = () => window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  let map, scenarioId, getSpeed;
  let fleet = [];                 // [{id, code, label, specialty, latlng, marker}]
  let history = [];               // newest first: the GeoJSON features returned by the API
  let placing = false;            // "Place on map" is waiting for a click
  let animation = null;           // setInterval id of the rover currently driving
  const fleetLayer = L.layerGroup();
  const incidentLayer = L.layerGroup();

  const $ = (id) => document.getElementById(id);
  const resultBox = () => $('dispatch-result');

  /** A square map badge with inline colour (the pin classes in app.css give it its shape and glow). */
  const badge = (cls, text, colour, size) => L.divIcon({
    className: '', iconSize: [size, size], iconAnchor: [size / 2, size / 2], popupAnchor: [0, -size / 2],
    html: `<div class="pin ${cls}" style="background:${colour}" aria-hidden="true">${esc(text)}</div>`,
  });

  /* ------------------------------------------------------------------------------ fleet */
  async function loadFleet() {
    const stations = await api(`/api/scenarios/${scenarioId}/stations/`);
    fleet = stations.features.map((f) => {
      const p = f.properties, sp = SPECIALTY[p.specialty] || SPECIALTY.general;
      const [lng, lat] = f.geometry.coordinates;
      const marker = L.marker([lat, lng], { icon: badge('pin-station', sp.letter, sp.colour, 24), title: p.label, zIndexOffset: 300 })
        .bindTooltip(`${p.label} - ${sp.label}`, { direction: 'top', offset: [0, -10] })
        .bindPopup(`<strong>${esc(p.label)}</strong><br>${esc(sp.label)} rover, parked at cell (${p.cell_x}, ${p.cell_y}).`)
        .addTo(fleetLayer);
      return { id: f.id, code: p.code, label: p.label, specialty: p.specialty, latlng: [lat, lng], marker };
    });
    $('fleet-count').textContent = `${fleet.length} rovers`;
    $('fleet-list').innerHTML = '';
    fleet.forEach((s) => {
      const sp = SPECIALTY[s.specialty] || SPECIALTY.general;
      const li = document.createElement('li');
      li.className = 'fleet-item';
      li.innerHTML = `<span class="fleet-dot" style="background:${sp.colour}" aria-hidden="true">${esc(sp.letter)}</span>` +
        `<button type="button" class="btn btn-link btn-sm p-0 align-baseline">${esc(s.label)}</button> <span class="text-secondary">${esc(sp.label)}</span>`;
      li.querySelector('button').addEventListener('click', () => { map.setView(s.latlng, Math.max(map.getZoom(), 18)); s.marker.openPopup(); });
      $('fleet-list').appendChild(li);
    });
  }

  /* ------------------------------------------------------------------ the dispatch animation */
  function stopAnimation() { if (animation) { clearInterval(animation); animation = null; } }

  /** Show the incident, the lines to every rover that was considered, then drive the chosen rover along its route. */
  function play(feature) {
    stopAnimation();
    incidentLayer.clearLayers();
    const p = feature.properties;
    const [ilng, ilat] = feature.geometry.coordinates;
    const spot = [ilat, ilng];
    const route = p.route.coordinates.map(([lng, lat]) => [lat, lng]);
    const meta = TYPE_META[p.incident_type] || { letter: '!', colour: '#c0392b' };
    const sent = p.station;
    const sp = SPECIALTY[sent ? sent.specialty : 'general'] || SPECIALTY.general;

    // The emergency itself.
    // "!" rather than a letter, so a wildfire is never mistaken for a Water rover; the colour says which kind of emergency.
    L.marker(spot, { icon: badge('pin-incident', '!', meta.colour, 38), zIndexOffset: 900, title: p.incident_type_label })
      .bindTooltip(`${p.incident_type_label} at cell (${p.cell_x}, ${p.cell_y})`, { direction: 'top', offset: [0, -12] })
      .addTo(incidentLayer);

    // The rovers that were in the running, with their distances: every other rover equipped for this emergency (solid),
    // plus the closest rover overall if it is not equipped (dotted), which is the one the dispatcher passed over.
    const others = fleet.filter((s) => !sent || s.id !== sent.id);
    const closest = others.reduce((best, s) => (!best || map.distance(spot, s.latlng) < map.distance(spot, best.latlng) ? s : best), null);
    others.filter((s) => s.specialty === p.required_specialty || s === closest).forEach((s) => {
      const equipped = s.specialty === p.required_specialty;
      L.polyline([spot, s.latlng], { className: 'consider-line', color: equipped ? '#9be6f0' : '#8fa6b6', weight: 1.5, opacity: 0.6, dashArray: equipped ? null : '3 6', interactive: true })
        .bindTooltip(`${s.label}: ${Math.round(map.distance(spot, s.latlng))} m${equipped ? '' : ' (not equipped)'}`, { sticky: true })
        .addTo(incidentLayer);
    });

    // The route: a faint full line, a glowing trail that grows, and the rover.
    L.polyline(route, { color: sp.colour, weight: 4, dashArray: '2 8', className: 'route-ghost', interactive: false }).addTo(incidentLayer);
    const trail = L.polyline([route[0]], { color: sp.colour, weight: 5, className: 'route-trail', interactive: false }).addTo(incidentLayer);
    const rover = L.marker(route[0], { icon: badge('pin-dispatch', sp.letter, sp.colour, 28), zIndexOffset: 1100, title: sent ? sent.label : 'Rover' }).addTo(incidentLayer);
    map.fitBounds(L.latLngBounds(route).extend(spot).pad(0.35), { maxZoom: 19 });
    // On a phone the controls sit below the map, so bring the map back into view to watch the rover go.
    if (window.matchMedia && window.matchMedia('(max-width: 991.98px)').matches) {
      $('map').scrollIntoView({ behavior: reducedMotion() ? 'auto' : 'smooth', block: 'start' });
    }

    // The pop-up on the map.
    const label = sent ? sent.label : 'A rover';
    const banner = $('dispatch-banner');
    banner.dataset.state = 'running';
    banner.innerHTML =
      '<button type="button" class="btn-close" aria-label="Dismiss"></button>' +
      `<div class="title"><span class="run-dot" aria-hidden="true"></span><span id="db-title">${esc(label)} running&hellip;</span></div>` +
      `<div class="small">${esc(p.incident_type_label)} reported &middot; ${esc(sp.label)} rover sent</div>` +
      '<div class="dispatch-progress"><div id="db-bar"></div></div>' +
      `<div class="small text-secondary d-flex justify-content-between"><span id="db-status">${Math.round(p.route_length_m)} m to go</span>` +
      `<span>ETA ${Math.round(p.eta_s)} s &middot; battery ${p.battery_cost}</span></div>`;
    banner.classList.remove('d-none');
    banner.querySelector('.btn-close').addEventListener('click', () => banner.classList.add('d-none'));

    const total = route.length - 1;
    const finish = () => {
      stopAnimation();
      rover.setLatLng(spot);
      trail.setLatLngs(route);
      banner.dataset.state = 'arrived';
      $('db-title').textContent = `${label} arrived`;
      $('db-bar').style.width = '100%';
      $('db-status').textContent = `Reached the ${p.incident_type_label.toLowerCase()} after ${Math.round(p.route_length_m)} m`;
    };
    if (reducedMotion() || total < 1) { finish(); return; }
    let i = 0;
    animation = setInterval(() => {
      i += 1;
      rover.setLatLng(route[i]);
      trail.setLatLngs(route.slice(0, i + 1));
      $('db-bar').style.width = `${Math.round((100 * i) / total)}%`;
      $('db-status').textContent = `${Math.round(p.route_length_m * (1 - i / total))} m to go`;
      if (i >= total) finish();
    }, STEP_MS / (getSpeed ? getSpeed() : 1));
  }

  /* ------------------------------------------------------------------------- history list */
  function renderHistory() {
    const ul = $('incident-list');
    ul.innerHTML = '';
    if (!history.length) { ul.innerHTML = '<li class="text-secondary">None yet.</li>'; return; }
    history.slice(0, 6).forEach((f) => {
      const p = f.properties;
      const when = new Date(p.created_at).toLocaleTimeString('en-IE', { hour: '2-digit', minute: '2-digit' });
      const li = document.createElement('li');
      li.innerHTML = `<button type="button" class="btn btn-link btn-sm p-0 text-start">${esc(p.incident_type_label)} &rarr; ${esc(p.station ? p.station.label : 'no rover')}</button>` +
        ` <span class="text-secondary">${esc(String(Math.round(p.distance_m)))} m &middot; ${esc(when)}</span>`;
      li.querySelector('button').addEventListener('click', () => { showSummary(f); play(f); });
      ul.appendChild(li);
    });
  }

  /** The text summary stays in the card after the pop-up is dismissed (and is read out to screen readers). */
  function showSummary(f) {
    const p = f.properties;
    resultBox().className = 'small';
    resultBox().innerHTML = `<strong>${esc(p.incident_type_label)}</strong> at cell (${p.cell_x}, ${p.cell_y}). ${esc(p.reason)}` +
      `<div class="text-secondary mt-1">Route ${Math.round(p.route_length_m)} m, battery ${p.battery_cost}, ETA ${Math.round(p.eta_s)} s.</div>`;
  }

  /* ---------------------------------------------------------------------- reporting */
  function setBusy(busy) {
    ['incident-btn', 'place-btn'].forEach((id) => { const b = $(id); if (b) b.disabled = busy; });
  }

  function setPlacing(on) {
    placing = on;
    const btn = $('place-btn');
    if (btn) { btn.setAttribute('aria-pressed', String(on)); btn.classList.toggle('active', on); btn.textContent = on ? 'Cancel placing' : 'Place on map'; }
    map.getContainer().classList.toggle('placing-incident', on);
    if (on) { resultBox().className = 'small'; resultBox().textContent = 'Click the map where the emergency is. Press Esc to cancel.'; }
  }

  /** POST a new incident ({} = random), then play the dispatch.  Errors from the API are shown in the card. */
  async function report(body) {
    setBusy(true);
    resultBox().className = 'small text-secondary';
    resultBox().textContent = 'Finding the closest rover...';
    try {
      const feature = await api(`/api/scenarios/${scenarioId}/incidents/`, { method: 'POST', body });
      history.unshift(feature);
      renderHistory();
      showSummary(feature);
      play(feature);
    } catch (err) {
      resultBox().className = 'small text-danger';
      resultBox().textContent = err instanceof TypeError ? 'Could not reach the server. Check your connection and try again.' : err.message;
    } finally { setBusy(false); }
  }

  /** Called by mission.js on every map click: returns true when "Place on map" used it. */
  function claimClick(e) {
    if (!placing) return false;
    setPlacing(false);
    report({ lng: e.latlng.lng, lat: e.latlng.lat });
    return true;
  }

  async function init(options) {
    ({ map, scenarioId, getSpeed } = options);
    fleetLayer.addTo(map);
    incidentLayer.addTo(map);
    const random = $('incident-btn'), place = $('place-btn'), clear = $('clear-incidents-btn');
    if (random) random.addEventListener('click', () => report({}));
    if (place) place.addEventListener('click', () => setPlacing(!placing));
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && placing) { setPlacing(false); resultBox().textContent = ''; } });
    if (clear && options.canEdit) {
      clear.classList.remove('d-none');
      clear.addEventListener('click', async () => {
        if (!window.confirm('Clear this scenario\'s incident history?')) return;
        try { await api(`/api/scenarios/${scenarioId}/incidents/`, { method: 'DELETE' }); history = []; renderHistory(); incidentLayer.clearLayers(); $('dispatch-banner').classList.add('d-none'); resultBox().textContent = ''; }
        catch (err) { resultBox().className = 'small text-danger'; resultBox().textContent = err.message; }
      });
    }
    try {
      await loadFleet();
      const recent = await api(`/api/scenarios/${scenarioId}/incidents/?limit=10`);
      history = recent.features;
      renderHistory();
    } catch (err) {
      resultBox().className = 'small text-danger';
      resultBox().textContent = `Could not load the rover fleet: ${err.message}`;
    }
  }

  window.Tether.Dispatch = { init, claimClick };
})();
