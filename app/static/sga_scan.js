// In-Browser-Kamera-Scanner (SGA-Einstiegsseite /sga/{election_id}).
//
// Scannt fortlaufend, bis ein gültiger Code erkannt wird - kein Timeout, keine blockierende "wird geprüft"-Meldung,
// die den Scan-Loop abbricht. So entfällt der Umweg über die native Kamera-App des Handys (dort dauert es meist
// 3-5 Sekunden, bis die Seite tatsächlich geöffnet ist - in dieser Zeit könnte jemand anderes den Code schon
// eingelöst haben). Erkennt der Scanner einen gültigen Code, wird sofort (ohne weitere Bestätigung) zur Ziel-URL
// navigiert, die im QR-Code steht.
//
// Hat trotzdem schon jemand anderes genau diesen Code eingelöst (Konflikt zweier gleichzeitiger Scans), landet
// man hier erneut mit einer Fehlermeldung UND `data-autostart="1"` (siehe routes/sga.py `_enter_with_token`) -
// dann startet die Kamera sofort wieder von selbst, damit direkt der nächste Code gescannt werden kann, ohne
// erst den Button antippen zu müssen.
(function () {
  "use strict";
  var root = document.getElementById("sga-scan-root");
  var startBox = document.getElementById("scan-start");
  var scanArea = document.getElementById("scan-area");
  var video = document.getElementById("scan-video");
  var statusEl = document.getElementById("scan-status");
  var scanBtn = document.getElementById("scan-btn");
  var cancelBtn = document.getElementById("scan-cancel");
  if (!startBox || !scanArea || !video || !scanBtn || !cancelBtn || typeof jsQR !== "function") return;

  var stream = null;
  var rafId = null;
  var canvas = document.createElement("canvas");
  var ctx = canvas.getContext("2d", { willReadFrequently: true });

  function stop() {
    if (rafId !== null) { window.cancelAnimationFrame(rafId); rafId = null; }
    if (stream) { stream.getTracks().forEach(function (t) { t.stop(); }); stream = null; }
    video.srcObject = null;
    scanArea.hidden = true;
    startBox.hidden = false;
  }

  function tick() {
    if (video.readyState === video.HAVE_ENOUGH_DATA) {
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      var imageData = ctx.getImageData(0, 0, canvas.width, canvas.height);
      var result = jsQR(imageData.data, imageData.width, imageData.height);
      if (result && result.data && result.data.indexOf(window.location.origin + "/") === 0) {
        statusEl.textContent = "Code erkannt - weiter ...";
        stop();
        window.location.href = result.data;
        return;
      }
    }
    rafId = window.requestAnimationFrame(tick);
  }

  function start() {
    statusEl.textContent = "Kamera wird gestartet ...";
    startBox.hidden = true;
    scanArea.hidden = false;
    navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } })
      .then(function (s) {
        stream = s;
        video.srcObject = s;
        return video.play();
      })
      .then(function () {
        statusEl.textContent = "Kamera läuft - auf den QR-Code am Beamer richten.";
        rafId = window.requestAnimationFrame(tick);
      })
      .catch(function () {
        statusEl.textContent = "Kamera-Zugriff nicht möglich. Bitte Code unten eingeben.";
        window.setTimeout(stop, 2500);
      });
  }

  scanBtn.addEventListener("click", start);
  cancelBtn.addEventListener("click", stop);

  if (root && root.dataset.autostart === "1") start();
})();
