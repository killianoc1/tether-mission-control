/* PWA glue: registers the service worker, offers the "Install" button and shows an offline badge. */
(function () {
  'use strict';

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js', { scope: '/' })
        .catch((err) => console.warn('Service worker registration failed:', err));
    });
    // Saved pages show the user's name, so forget them when the user signs out.
    document.querySelectorAll('form[action$="/accounts/logout/"]').forEach((form) => {
      form.addEventListener('submit', () => {
        if (navigator.serviceWorker.controller) navigator.serviceWorker.controller.postMessage('clear-pages');
      });
    });
  }

  // "Install app" button: the browser fires beforeinstallprompt when the app is installable.
  const installButton = document.getElementById('install-btn');
  let deferredPrompt = null;
  window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault();
    deferredPrompt = event;
    if (installButton) installButton.classList.remove('d-none');
  });
  if (installButton) {
    installButton.addEventListener('click', async () => {
      if (!deferredPrompt) return;
      deferredPrompt.prompt();
      await deferredPrompt.userChoice;
      deferredPrompt = null;
      installButton.classList.add('d-none');
    });
  }
  window.addEventListener('appinstalled', () => { if (installButton) installButton.classList.add('d-none'); });

  // Offline badge in the navbar.
  const badge = document.getElementById('offline-badge');
  function showConnection() { if (badge) badge.classList.toggle('d-none', navigator.onLine); }
  window.addEventListener('online', showConnection);
  window.addEventListener('offline', showConnection);
  showConnection();
})();
