// Beamer-Anzeige (SGA-Live-Modus): Hintergrund-Polling statt sichtbarem Meta-Refresh.
// Aktualisiert nur die Stellen, die sich tatsächlich geändert haben; ein echtes location.reload()
// passiert nur bei einem Phasenwechsel (z. B. planned -> running), nicht bei jedem Abruf.
(function () {
  "use strict";
  var root = document.getElementById("beamer-root");
  if (!root) return;
  var electionId = root.dataset.electionId;
  var listMode = root.dataset.listMode === "1";
  var phase = root.dataset.phase;

  function phaseKey(d) {
    if (d.status !== "planned") return d.status;
    return "planned:" + (d.total > 0 && d.scanned >= d.total ? "ready" : "waiting");
  }

  function applyCounts(d) {
    var scannedEl = document.getElementById("count-scanned");
    var usedEl = document.getElementById("count-used");
    if (scannedEl) scannedEl.textContent = d.scanned;
    if (usedEl) usedEl.textContent = d.used;
    document.querySelectorAll(".count-total").forEach(function (el) { el.textContent = d.total; });
  }

  function applyNext(d) {
    var img = document.getElementById("next-qr");
    var code = document.getElementById("next-code");
    var empty = document.getElementById("next-empty");
    if (d.next_token) {
      if (img) {
        if (img.dataset.tokenId !== String(d.next_token_id)) {
          img.src = "/admin/elections/" + electionId + "/beamer-qr.svg?v=" + d.next_token_id;
          img.dataset.tokenId = String(d.next_token_id);
        }
        img.hidden = false;
      }
      if (code) code.textContent = d.next_token;
      if (empty) empty.hidden = true;
    } else {
      if (img) img.hidden = true;
      if (code) code.textContent = "";
      if (empty) empty.hidden = false;
    }
  }

  function applyRest(d) {
    var list = document.getElementById("rest-list");
    var empty = document.getElementById("rest-empty");
    if (!list) return;
    var rest = d.rest || [];
    list.innerHTML = "";
    rest.forEach(function (code) {
      var li = document.createElement("li");
      var el = document.createElement("code");
      el.textContent = code;
      li.appendChild(el);
      list.appendChild(li);
    });
    list.hidden = rest.length === 0;
    if (empty) empty.hidden = rest.length > 0;
  }

  function poll() {
    var url = "/admin/elections/" + electionId + "/beamer-status.json" + (listMode ? "?list_mode=1" : "");
    fetch(url, { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) { window.setTimeout(poll, 3000); return; }
        if (phaseKey(d) !== phase) {
          window.location.reload();
          return;
        }
        applyCounts(d);
        if (listMode) { applyRest(d); } else { applyNext(d); }
        window.setTimeout(poll, 1500);
      })
      .catch(function () { window.setTimeout(poll, 3000); });
  }
  window.setTimeout(poll, 1500);

  // Bildschirm wach halten (Wake Lock API) - rein optional, der Beamer funktioniert auch ohne.
  var wakeBtn = document.getElementById("wakelock-btn");
  if (wakeBtn && "wakeLock" in navigator) {
    var sentinel = null;

    function setLabel(on) {
      wakeBtn.textContent = on ? "🔆 Bildschirm wach halten: an" : "🔆 Bildschirm wach halten: aus";
      wakeBtn.classList.toggle("primary", on);
    }

    function release() {
      if (sentinel) { sentinel.release().catch(function () {}); sentinel = null; }
      setLabel(false);
    }

    function acquire() {
      navigator.wakeLock.request("screen").then(function (s) {
        sentinel = s;
        setLabel(true);
        sentinel.addEventListener("release", function () { sentinel = null; setLabel(false); });
      }).catch(function () { setLabel(false); });
    }

    wakeBtn.hidden = false;
    wakeBtn.addEventListener("click", function () { sentinel ? release() : acquire(); });
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible" && wakeBtn.classList.contains("primary") && !sentinel) acquire();
    });
  }

  // Eckbox (fester Einstiegs-QR) frei verschiebbar per Ziehgriff - Größe bleibt über den nativen CSS-Ziehgriff
  // unten rechts in der Box regelbar (siehe style.css .beamer-corner), unabhängig von der Position hier.
  var corner = document.getElementById("beamer-corner");
  var handle = document.getElementById("beamer-corner-handle");
  if (corner && handle) {
    var STORAGE_KEY = "beamerCornerPos";

    function clamp(left, top) {
      var maxLeft = Math.max(0, window.innerWidth - corner.offsetWidth);
      var maxTop = Math.max(0, window.innerHeight - corner.offsetHeight);
      return { left: Math.min(Math.max(left, 0), maxLeft), top: Math.min(Math.max(top, 0), maxTop) };
    }

    function place(left, top) {
      var p = clamp(left, top);
      corner.style.left = p.left + "px";
      corner.style.top = p.top + "px";
      corner.style.right = "auto";
    }

    try {
      var saved = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "null");
      if (saved && typeof saved.left === "number" && typeof saved.top === "number") place(saved.left, saved.top);
    } catch (e) { /* kein localStorage (privates Fenster o. ä.) - Startposition aus CSS bleibt */ }

    var dragging = false, startX = 0, startY = 0, startLeft = 0, startTop = 0;

    function onMove(e) {
      if (!dragging) return;
      place(startLeft + (e.clientX - startX), startTop + (e.clientY - startY));
    }

    function onUp() {
      if (!dragging) return;
      dragging = false;
      try {
        var rect = corner.getBoundingClientRect();
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ left: rect.left, top: rect.top }));
      } catch (e) { /* kein localStorage - Position gilt nur für diese Seitenansicht */ }
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    }

    handle.addEventListener("pointerdown", function (e) {
      var rect = corner.getBoundingClientRect();
      dragging = true;
      startX = e.clientX;
      startY = e.clientY;
      startLeft = rect.left;
      startTop = rect.top;
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      e.preventDefault();
    });
  }
})();
