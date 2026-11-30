// SGA-Punktewahl: sobald eine Punktzahl in einem Dropdown gewählt wird, wird sie in allen anderen
// Dropdowns gesperrt (ausgegraut) - jede Punktzahl kann nur einmal vergeben werden. Reiner Komfort:
// der Server prüft dieselbe Regel unabhängig davon noch einmal (funktioniert auch ohne JavaScript).
(function () {
  "use strict";
  var selects = Array.prototype.slice.call(document.querySelectorAll(".pointsselect"));
  if (!selects.length) return;

  function refresh() {
    var takenBy = {};
    selects.forEach(function (s) {
      if (s.value) takenBy[s.value] = s;
    });
    selects.forEach(function (s) {
      Array.prototype.forEach.call(s.options, function (opt) {
        if (!opt.value) return;
        var owner = takenBy[opt.value];
        opt.disabled = !!(owner && owner !== s);
      });
    });
  }

  selects.forEach(function (s) {
    s.addEventListener("change", refresh);
  });
  refresh();
})();
