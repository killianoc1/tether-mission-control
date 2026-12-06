/* Owner-only buttons on the mission page: edit name and description, re-run the route, delete the scenario.
 * The server enforces who may do this; ``canEdit`` only decides whether the buttons are shown.
 * mission.js calls Owner.init() on page load.
 */
(function () {
  'use strict';
  const { api } = window.Tether;

  function init({ scenarioId, canEdit, showError }) {
    if (canEdit) {
      // Edit mode: rename / re-describe the scenario via PATCH (geometry is derived from the seed, so not editable).
      const editBtn = document.getElementById('edit-btn');
      const editForm = document.getElementById('edit-scenario-form');
      const editError = document.getElementById('edit-error');
      const editModal = new bootstrap.Modal(document.getElementById('editScenarioModal'));
      editBtn.classList.remove('d-none');
      editBtn.addEventListener('click', () => {
        document.getElementById('e-name').value = editBtn.dataset.name;
        document.getElementById('e-desc').value = editBtn.dataset.description;
        editError.classList.add('d-none');
        editModal.show();
      });
      editForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const save = document.getElementById('edit-save-btn');
        const name = document.getElementById('e-name').value.trim();
        const description = document.getElementById('e-desc').value.trim();
        editError.classList.add('d-none');
        if (!name) { editError.textContent = 'Name is required.'; editError.classList.remove('d-none'); return; }
        save.disabled = true; save.textContent = 'Saving...';
        try {
          await api(`/api/scenarios/${scenarioId}/`, { method: 'PATCH', body: { name, description } });
          window.location.reload();
        } catch (err) {
          editError.textContent = err.message; editError.classList.remove('d-none');
          save.disabled = false; save.textContent = 'Save changes';
        }
      });

      const rerun = document.getElementById('rerun-btn'), del = document.getElementById('delete-btn');
      rerun.classList.remove('d-none'); del.classList.remove('d-none');
      rerun.addEventListener('click', async () => {
        rerun.disabled = true; rerun.textContent = 'Running...';
        try { await api(`/api/scenarios/${scenarioId}/simulate/`, { method: 'POST', body: { replace: true } }); window.location.reload(); }
        catch (err) { showError(err.message); rerun.disabled = false; rerun.textContent = 'Re-run route'; }
      });
      del.addEventListener('click', async () => {
        if (!window.confirm('Delete this scenario and all of its runs?')) return;
        try { await api(`/api/scenarios/${scenarioId}/`, { method: 'DELETE' }); window.location.href = '/'; }
        catch (err) { showError(err.message); }
      });
    }
  }

  window.Tether.Owner = { init };
})();
