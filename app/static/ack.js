// Bestätigt sofort beim Laden, dass diese Seite tatsächlich im Browser gerendert wurde (nicht nur von einer
// stillen Link-Vorschau einer QR-Scanner-App abgerufen) - erst das markiert den Code/Token als "ausgegeben"
// (Beamer-Fortschritt), siehe `routes/vote.py` `/vote/ack` bzw. `routes/sga.py` `/sga/ack`. Fire-and-forget:
// die eigentliche Sperre gegen Doppelstimmen passiert unabhängig davon erst beim Abschicken.
(function () {
  "use strict";
  var root = document.getElementById("ack-root");
  if (!root) return;
  var url = root.dataset.ackUrl;
  var field = root.dataset.ackField;
  var value = root.dataset.ackValue;
  if (!url || !field || !value) return;
  fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: field + "=" + encodeURIComponent(value),
  }).catch(function () {});
})();
