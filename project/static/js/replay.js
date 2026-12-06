/* Mission telemetry: the numbers and charts that sit beside the replay.
 *
 * mission.js owns the map and the replay clock.  It calls Telemetry.init() once with the rover's route and
 * Telemetry.update(step) whenever the replay moves, so this file only turns positions into readings:
 *   battery, radio signal (distance to base vs radio range), distance to target, terrain and mission phase.
 * The charts are small hand-drawn SVGs (no chart library), each with the whole run dimmed and the part
 * already driven highlighted, plus a cursor at the current step.
 */
(function () {
  'use strict';
  const { fmt } = window.Tether;
  const SVG = 'http://www.w3.org/2000/svg';
  const $ = (id) => document.getElementById(id);

  /** Great-circle distance in metres between two [lng, lat] points (haversine). */
  function metres(a, b) {
    const R = 6371008.8, rad = Math.PI / 180;
    const dLat = (b[1] - a[1]) * rad, dLng = (b[0] - a[0]) * rad;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(a[1] * rad) * Math.cos(b[1] * rad) * Math.sin(dLng / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  }

  /** A tiny line/area chart.  ``values`` has one number per replay step. */
  function makeChart(host, values, { max, colour, flags = [] }) {
    const W = 280, H = 64, PAD = 4, n = values.length;
    const x = (i) => PAD + (n <= 1 ? 0 : (i / (n - 1)) * (W - 2 * PAD));
    const y = (v) => H - PAD - (max <= 0 ? 0 : (Math.max(0, Math.min(v, max)) / max) * (H - 2 * PAD));
    const el = (name, attrs, parent) => {
      const node = document.createElementNS(SVG, name);
      Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
      (parent || svg).appendChild(node);
      return node;
    };
    const svg = document.createElementNS(SVG, 'svg');
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    svg.setAttribute('preserveAspectRatio', 'none');
    svg.setAttribute('class', 'tele-chart');
    svg.setAttribute('aria-hidden', 'true');       // the numbers beside the chart are the accessible version
    host.replaceChildren(svg);

    const pts = values.map((v, i) => [x(i), y(v)]);
    const line = (upTo) => pts.slice(0, upTo + 1).map((p) => p.join(',')).join(' ');
    el('line', { x1: PAD, x2: W - PAD, y1: H - PAD, y2: H - PAD, class: 'tele-axis' });
    flags.forEach((on, i) => { if (on) el('rect', { x: x(i) - 1, y: H - PAD - 3, width: 2, height: 3, class: 'tele-flag' }); });
    el('polyline', { points: line(n - 1), fill: 'none', stroke: colour, 'stroke-width': 1.5, opacity: 0.3, 'vector-effect': 'non-scaling-stroke' });
    const area = el('polygon', { fill: colour, opacity: 0.16 });
    const done = el('polyline', { fill: 'none', stroke: colour, 'stroke-width': 2.2, 'stroke-linejoin': 'round', 'vector-effect': 'non-scaling-stroke', class: 'tele-glow' });
    const cursor = el('line', { y1: PAD, y2: H - PAD, class: 'tele-cursor' });
    const dot = el('circle', { r: 3.2, fill: colour, stroke: '#fff', 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke' });

    return function draw(step) {
      const i = Math.min(step, n - 1);
      done.setAttribute('points', line(i));
      area.setAttribute('points', `${x(0)},${H - PAD} ${line(i)} ${x(i)},${H - PAD}`);
      cursor.setAttribute('x1', x(i)); cursor.setAttribute('x2', x(i));
      dot.setAttribute('cx', pts[i][0]); dot.setAttribute('cy', pts[i][1]);
    };
  }

  const signalLabel = (pct) => (pct >= 60 ? 'Strong' : pct >= 25 ? 'Fair' : pct > 0 ? 'Weak' : 'Lost');

  const Telemetry = {
    data: null,
    draws: [],

    /** cfg: {positions, base, target, battery, commRadiusM, hazardCells:Set, success} for the run being followed. */
    init(cfg) {
      const { positions, base, target, battery, commRadiusM, hazardCells } = cfg;
      const lngLat = positions.map((p) => [p[0], p[1]]);
      const toTarget = lngLat.map((p) => metres(p, target));
      const toBase = lngLat.map((p) => metres(p, base));
      const signal = toBase.map((d) => Math.max(0, 1 - d / commRadiusM) * 100);
      const batt = positions.map((p) => (p[2] / battery) * 100);
      const inHazard = positions.map((p) => hazardCells.has(`${p[3]},${p[4]}`));
      let travelled = 0;
      const odometer = lngLat.map((p, i) => (travelled += i ? metres(lngLat[i - 1], p) : 0));
      // The turning point is the step where the rover was closest to the target.
      const turn = toTarget.indexOf(Math.min(...toTarget));
      this.data = { positions, toTarget, toBase, signal, batt, inHazard, odometer, turn, last: positions.length - 1, cfg };

      this.draws = [
        makeChart($('chart-battery'), batt, { max: 100, colour: '#3ddc97', flags: inHazard }),
        makeChart($('chart-signal'), signal, { max: 100, colour: '#f0c040' }),
        makeChart($('chart-target'), toTarget, { max: Math.max(...toTarget, 1), colour: '#ff6b81' }),
      ];
      $('tele-empty').classList.add('d-none');
      $('tele-body').classList.remove('d-none');
      this.update(0);
    },

    /** Show the readings for replay step ``step``. */
    update(step) {
      const d = this.data;
      if (!d) return;
      const i = Math.min(step, d.last);
      const b = d.batt[i], s = d.signal[i];
      $('t-battery').textContent = `${fmt(d.positions[i][2], 1)}`;
      $('t-battery-pct').textContent = `${Math.round(b)}%`;
      const bar = $('t-battery-bar');
      bar.style.width = `${Math.max(0, Math.min(100, b))}%`;
      bar.className = `tele-bar-fill ${b < 20 ? 'is-low' : b < 45 ? 'is-mid' : ''}`;
      $('t-signal').textContent = signalLabel(s);
      $('t-signal-pct').textContent = `${Math.round(s)}%`;
      document.querySelectorAll('#t-signal-bars i').forEach((bar, k) => bar.classList.toggle('on', s > k * 25 + 1));
      $('t-target').textContent = `${Math.round(d.toTarget[i]).toLocaleString('en-IE')} m`;
      $('t-terrain').textContent = d.inHazard[i] ? 'Hazard' : 'Clear';
      $('t-terrain').classList.toggle('is-hazard', d.inHazard[i]);
      $('t-travelled').textContent = `${Math.round(d.odometer[i]).toLocaleString('en-IE')} m`;

      let phase;
      if (i === 0) phase = 'At base, ready';
      else if (i >= d.last) phase = d.cfg.success ? 'Home, mission complete' : 'Mission ended';
      else if (i < d.turn) phase = 'Heading to target';
      else if (i === d.turn) phase = 'At target';
      else phase = 'Returning to base';
      $('t-phase').textContent = phase;
      $('t-phase').dataset.phase = i >= d.last ? (d.cfg.success ? 'ok' : 'bad') : 'go';

      $('c-battery').textContent = `${Math.round(b)}%`;
      $('c-signal').textContent = `${Math.round(s)}%`;
      $('c-target').textContent = `${Math.round(d.toTarget[i])} m`;
      this.draws.forEach((draw) => draw(i));
    },
  };

  window.Tether.Telemetry = Telemetry;
})();
