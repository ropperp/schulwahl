// Wartezimmer (SGA-Live-Modus): Hintergrund-Polling statt sichtbarem Meta-Refresh.
// Sobald die Wahl startet, wird automatisch zum Stimmzettel weitergeleitet (GET /t/{token}, funktioniert
// unabhängig davon, ob der Zugang ursprünglich per Scan oder per manueller Eingabe erfasst wurde).
(function () {
  "use strict";
  var root = document.getElementById("wait-root");
  if (!root) return;
  var token = root.dataset.token;
  if (!token) return;

  function poll() {
    fetch("/sga/wait-status?token=" + encodeURIComponent(token), { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) { window.setTimeout(poll, 4000); return; }
        if (d.status !== "planned") {
          window.location.href = "/t/" + encodeURIComponent(token);
          return;
        }
        var scannedEl = document.getElementById("wait-scanned");
        var totalEl = document.getElementById("wait-total");
        if (scannedEl) scannedEl.textContent = d.scanned;
        if (totalEl) totalEl.textContent = d.total;
        window.setTimeout(poll, 2000);
      })
      .catch(function () { window.setTimeout(poll, 4000); });
  }
  window.setTimeout(poll, 2000);
})();
