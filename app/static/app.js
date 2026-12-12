// Bestätigungsdialog für Formulare mit data-confirm (inline-JS ist per CSP gesperrt)
document.addEventListener("submit", function (ev) {
  var msg = ev.target.getAttribute && ev.target.getAttribute("data-confirm");
  if (msg && !window.confirm(msg)) ev.preventDefault();
});
// Wahlcode beim Tippen in Großbuchstaben umwandeln
document.addEventListener("input", function (ev) {
  if (ev.target.classList && ev.target.classList.contains("codeinput")) {
    var pos = ev.target.selectionStart;
    ev.target.value = ev.target.value.toUpperCase();
    try { ev.target.setSelectionRange(pos, pos); } catch (e) {}
  }
});
// Readonly-Textfelder zum Copy-Paste (z. B. der KI-Prompt bei der Personenliste): Klick markiert alles
document.addEventListener("click", function (ev) {
  if (ev.target.classList && ev.target.classList.contains("selectall")) ev.target.select();
});
// Button mit data-copy-target="#id": kopiert den Text/Wert des Zielelements in die Zwischenablage
// (z. B. der KI-Prompt bei der Personenliste - deutlicher als "irgendwo hinklicken", siehe CLAUDE.md)
document.addEventListener("click", function (ev) {
  var btn = ev.target.closest && ev.target.closest(".copybtn");
  if (!btn) return;
  var sel = btn.getAttribute("data-copy-target");
  var el = sel && document.querySelector(sel);
  if (!el) return;
  var text = el.value !== undefined ? el.value : el.textContent;
  var showCopied = function () {
    var original = btn.dataset.label || btn.textContent;
    btn.dataset.label = original;
    btn.textContent = "Kopiert ✓";
    window.setTimeout(function () { btn.textContent = original; }, 1500);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(showCopied, function () {
      if (el.select) el.select();
    });
  } else if (el.select) {
    el.select();
  }
});
// Benutzer-Menü schließen bei Klick daneben oder Escape
document.addEventListener("click", function (ev) {
  document.querySelectorAll("details.usermenu[open]").forEach(function (d) { if (!d.contains(ev.target)) d.removeAttribute("open"); });
});
document.addEventListener("keydown", function (ev) {
  if (ev.key === "Escape") document.querySelectorAll("details.usermenu[open]").forEach(function (d) { d.removeAttribute("open"); });
});
// Formulare mit data-reload-after (z. B. Codes erzeugen): das Ergebnis (PDF) öffnet in einem neuen Tab,
// diese Seite lädt danach neu und zeigt die aktuellen Zahlen und die Erfolgsmeldung.
document.addEventListener("submit", function (ev) {
  var ms = ev.target.getAttribute && ev.target.getAttribute("data-reload-after");
  if (ms && !ev.defaultPrevented) setTimeout(function () { window.location.reload(); }, parseInt(ms, 10) || 1500);
});
