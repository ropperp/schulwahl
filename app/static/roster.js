// Personenliste: Suche (Name/Kürzel) mit Dropdown-Vorschlägen und Haken umschalten - alles per fetch(),
// ohne Seitenneuladen (siehe app/roster.py, CLAUDE.md "Personenliste"). Die Erfolgsmeldung nach dem
// Umschalten (showToast) trägt einen "Rückgängig"-Link, der denselben Toggle einfach noch einmal auslöst.
(function () {
  "use strict";
  var root = document.getElementById("roster-root");
  if (!root) return;
  var people;
  try {
    people = JSON.parse(root.dataset.roster || "[]");
  } catch (e) {
    people = [];
  }
  var csrfToken = root.dataset.csrf || "";
  var search = document.getElementById("roster-search");
  var suggestions = document.getElementById("roster-suggestions");
  var list = document.getElementById("roster-list");
  var errorEl = document.getElementById("roster-error");
  var countEl = document.getElementById("roster-count");
  var toastEl = document.getElementById("roster-toast");
  var toastTimer = null;
  var activeIndex = -1;
  var currentMatches = [];

  function label(p) {
    return p.last_name + ", " + p.first_name + " (" + p.short + ")";
  }

  function appendBadges(container, p) {
    if (p.eligible_day) {
      var tag1 = document.createElement("span");
      tag1.className = "tag tag-day";
      tag1.textContent = "Tag";
      container.appendChild(document.createTextNode(" "));
      container.appendChild(tag1);
    }
    if (p.eligible_evening) {
      var tag2 = document.createElement("span");
      tag2.className = "tag tag-evening";
      tag2.textContent = "Abend";
      container.appendChild(document.createTextNode(" "));
      container.appendChild(tag2);
    }
  }

  function showToast(msg, undoId) {
    if (!toastEl) return;
    toastEl.innerHTML = "";
    var span = document.createElement("span");
    span.textContent = msg;
    toastEl.appendChild(span);
    if (undoId != null) {
      var undoBtn = document.createElement("button");
      undoBtn.type = "button";
      undoBtn.className = "toastundo";
      undoBtn.textContent = "Rückgängig";
      undoBtn.addEventListener("click", function () { toggle(undoId); });
      toastEl.appendChild(document.createTextNode(" "));
      toastEl.appendChild(undoBtn);
    }
    toastEl.classList.add("show");
    if (toastTimer) window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(function () { toastEl.classList.remove("show"); }, 4000);
  }

  function updateCount() {
    if (!countEl) return;
    var votedCount = people.filter(function (p) { return p.voted; }).length;
    countEl.textContent = "Liste (" + votedCount + "/" + people.length + " abgehakt)";
  }

  function sortedPeople() {
    var open = people.filter(function (p) { return !p.voted; });
    var voted = people.filter(function (p) { return p.voted; });
    var byName = function (a, b) { return label(a).localeCompare(label(b), "de"); };
    open.sort(byName);
    voted.sort(byName);
    return open.concat(voted);
  }

  function renderList() {
    updateCount();
    list.innerHTML = "";
    sortedPeople().forEach(function (p) {
      var li = document.createElement("li");
      li.className = p.voted ? "rosteritem voted" : "rosteritem";
      var btn = document.createElement("button");
      btn.type = "button";
      var nameEl = document.createElement("span");
      nameEl.className = "name";
      nameEl.textContent = label(p);
      btn.appendChild(nameEl);
      appendBadges(btn, p);
      btn.addEventListener("click", function () { toggle(p.id); });
      li.appendChild(btn);
      list.appendChild(li);
    });
  }

  function showError(msg) {
    errorEl.textContent = msg;
    errorEl.hidden = !msg;
  }

  function toggle(id) {
    var body = "csrf_token=" + encodeURIComponent(csrfToken);
    fetch("/admin/roster/" + id + "/toggle", {
      method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: body
    }).then(function (r) {
      if (!r.ok) throw new Error("Fehler " + r.status);
      return r.json();
    }).then(function (data) {
      var p = people.find(function (x) { return x.id === data.id; });
      if (p) p.voted = data.voted;
      showError("");
      renderList();
      if (p) showToast(label(p) + (p.voted ? " wurde abgehakt." : " wurde wieder aufgehakt."), p.id);
    }).catch(function () {
      showError("Haken konnte nicht gespeichert werden - bitte Seite neu laden und erneut versuchen.");
    });
  }

  function closeSuggestions() {
    suggestions.hidden = true;
    suggestions.innerHTML = "";
    currentMatches = [];
    activeIndex = -1;
  }

  function matches(term) {
    term = term.trim().toLowerCase();
    if (!term) return [];
    return people.filter(function (p) {
      return p.short.toLowerCase().indexOf(term) !== -1 ||
             p.last_name.toLowerCase().indexOf(term) !== -1 ||
             p.first_name.toLowerCase().indexOf(term) !== -1;
    }).slice(0, 8);
  }

  function renderSuggestions() {
    suggestions.innerHTML = "";
    currentMatches.forEach(function (p, i) {
      var li = document.createElement("li");
      li.className = i === activeIndex ? "active" : "";
      var nameEl = document.createElement("span");
      nameEl.textContent = label(p) + (p.voted ? " ✓" : "");
      li.appendChild(nameEl);
      appendBadges(li, p);
      li.addEventListener("mousedown", function (ev) {
        ev.preventDefault();
        select(p);
      });
      suggestions.appendChild(li);
    });
    suggestions.hidden = currentMatches.length === 0;
  }

  function select(p) {
    toggle(p.id);
    search.value = "";
    closeSuggestions();
    search.focus();
  }

  search.addEventListener("input", function () {
    currentMatches = matches(search.value);
    activeIndex = currentMatches.length ? 0 : -1;
    renderSuggestions();
  });

  search.addEventListener("keydown", function (ev) {
    if (suggestions.hidden || !currentMatches.length) return;
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      activeIndex = (activeIndex + 1) % currentMatches.length;
      renderSuggestions();
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      activeIndex = (activeIndex - 1 + currentMatches.length) % currentMatches.length;
      renderSuggestions();
    } else if (ev.key === "Enter") {
      ev.preventDefault();
      if (activeIndex >= 0) select(currentMatches[activeIndex]);
    } else if (ev.key === "Escape") {
      closeSuggestions();
    }
  });

  document.addEventListener("click", function (ev) {
    if (!root.contains(ev.target)) closeSuggestions();
  });

  renderList();
})();
