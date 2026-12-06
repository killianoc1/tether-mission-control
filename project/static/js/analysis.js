/* Spatial-analysis overlays on the mission map: danger zones (Q6, hazard clusters) and safe ground (Q7).
 * Each overlay is fetched from the API the first time its switch is turned on, then kept.
 * mission.js calls Analysis.init() once the map exists.
 */
(function () {
  'use strict';
  const { api, timingLabel } = window.Tether;

  function init({ map, scenarioId, showError }) {
    // Each overlay is fetched from the API the first time its switch is turned on, then kept.
    const analysisLayers = { clusters: L.layerGroup(), safe: L.layerGroup() };
    const analysisSummary = {};
    const timing = {};   // how long PostGIS took, per overlay (shown next to the result)
    const onTiming = (key) => (t) => { timing[key] = timingLabel(t); };
    const m2 = (v) => `${Math.round(v).toLocaleString('en-IE')} m\u00b2`;

    const analysisLoaders = {
      // Q6: ST_ClusterDBSCAN groups touching hazard cells into zones.  Outline only, so the cells stay visible.
      async clusters() {
        const zones = await api(`/api/scenarios/${scenarioId}/hazard-clusters/`, { onTiming: onTiming('clusters') });
        L.geoJSON(zones, {
          style: { color: '#9a3b00', weight: 3, fill: false },
          onEachFeature: (f, l) => l.bindTooltip(
            `Danger zone: ${f.properties.cells} cells, ${m2(f.properties.area_m2)}, ${Math.round(f.properties.distance_to_base_m)} m from base`,
            { sticky: true }),
        }).addTo(analysisLayers.clusters);
        const n = zones.features.length;
        return n ? `${n} danger zone${n === 1 ? '' : 's'}: ${zones.features.map((f) => `${f.properties.cells} cells`).join(', ')}.` : 'No hazards in this scenario.';
      },
      // Q7: ST_Difference of the radio coverage and the hazard/obstacle cells.
      async safe() {
        const zone = await api(`/api/scenarios/${scenarioId}/safe-coverage/`, { onTiming: onTiming('safe') });
        L.geoJSON(zone, { style: { color: '#007a5a', weight: 1, fillColor: '#009e73', fillOpacity: 0.35 }, interactive: false })
          .addTo(analysisLayers.safe);
        const p = zone.properties;
        return `${p.safe_pct}% of the radio coverage is safe ground (${m2(p.safe_area_m2)} of ${m2(p.coverage_area_m2)}).`;
      },
    };

    document.querySelectorAll('[data-analysis]').forEach((box) => {
      const key = box.dataset.analysis;
      const note = document.getElementById(`note-${key}`);
      box.addEventListener('change', async () => {
        if (!box.checked) { map.removeLayer(analysisLayers[key]); note.textContent = ''; return; }
        try {
          if (!analysisSummary[key]) analysisSummary[key] = await analysisLoaders[key]();
          analysisLayers[key].addTo(map);
          note.textContent = timing[key] ? `${analysisSummary[key]} (${timing[key]})` : analysisSummary[key];
        } catch (err) { box.checked = false; showError(err.message); }
      });
    });
  }

  window.Tether.Analysis = { init };
})();
