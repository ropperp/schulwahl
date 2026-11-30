// Wartezimmer (Live-/Wahlbüro-Modus einer Standardwahl): Hintergrund-Polling statt sichtbarem Meta-Refresh.
// Sobald die Wahl startet, wird automatisch zum Stimmzettel weitergeleitet (GET /c/{code}).
(function () {
  "use strict";
  var root = document.getElementById("wait-root");
  if (!root) return;
  var code = root.dataset.code;
  if (!code) return;

  function poll() {
    fetch("/vote/wait-status?code=" + encodeURIComponent(code), { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) { window.setTimeout(poll, 4000); return; }
        if (d.status !== "planned") {
          window.location.href = "/c/" + encodeURIComponent(code);
          return;
        }
        window.setTimeout(poll, 2000);
      })
      .catch(function () { window.setTimeout(poll, 4000); });
  }
  window.setTimeout(poll, 2000);
})();
