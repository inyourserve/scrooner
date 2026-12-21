// Reviewer Desk: company autocomplete and verdict keyboard shortcuts. No dependencies.
(function () {
  // True while the user is typing: shortcuts must never fire then.
  function isTyping(el) {
    if (!el || !el.tagName) return false;
    if (el.isContentEditable) return true;
    var tag = el.tagName.toLowerCase();
    if (tag === "textarea" || tag === "select") return true;
    if (tag === "input") return ["radio", "checkbox", "button", "submit", "reset"].indexOf(el.type) === -1;
    return false;
  }

  // A select marked data-autosubmit submits its form on change (no inline handlers).
  document.querySelectorAll("select[data-autosubmit]").forEach(function (sel) {
    sel.addEventListener("change", function () { sel.form.requestSubmit ? sel.form.requestSubmit() : sel.form.submit(); });
  });
  var box = document.querySelector("[data-company-search]");
  if (box) {
    var input = box.querySelector("input");
    var list = box.querySelector(".rv-suggest");
    var timer = null, focus = -1, items = [];
    function render(results) {
      list.innerHTML = "";
      items = results.map(function (r) {
        var li = document.createElement("li");
        var a = document.createElement("a");
        a.href = r.url;
        var b = document.createElement("b"); b.textContent = r.ticker || "—";
        var span = document.createElement("span"); span.textContent = r.name;
        var small = document.createElement("small"); small.textContent = (r.served ? "served" : "not served") + (r.fsn ? " · FSN" : "") + " · CIK " + r.cik;
        a.append(b, span, small); li.append(a); list.append(li); return a;
      });
      list.hidden = items.length === 0; focus = -1;
    }
    input.addEventListener("input", function () {
      clearTimeout(timer);
      var q = input.value.trim();
      if (!q) { render([]); return; }
      timer = setTimeout(function () {
        fetch(box.dataset.companySearch + "?q=" + encodeURIComponent(q), {headers: {"Accept": "application/json"}})
          .then(function (r) { return r.json(); }).then(function (d) { render(d.results || []); }).catch(function () { render([]); });
      }, 180);
    });
    input.addEventListener("keydown", function (e) {
      if (!items.length) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (focus >= 0) items[focus].classList.remove("is-focus");
        focus = (focus + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length;
        items[focus].classList.add("is-focus");
      } else if (e.key === "Enter" && focus >= 0) { e.preventDefault(); window.location = items[focus].href; }
    });
  }

  var form = document.querySelector("[data-verdict-form]");
  if (form) {
    var wrong = form.querySelector("[data-wrong-fields]");
    function sync() {
      var checked = form.querySelector("input[name=outcome]:checked");
      wrong.hidden = !(checked && checked.value === "wrong");
    }
    form.addEventListener("change", sync); sync();
    var keys = {c: "correct", w: "wrong", u: "unsure", x: "cant_verify"};
    document.addEventListener("keydown", function (e) {
      if (isTyping(e.target) || e.metaKey || e.ctrlKey || e.altKey || e.isComposing || e.defaultPrevented) return;
      var k = (e.key || "").toLowerCase();
      if (keys[k] && !e.shiftKey) {
        var radio = form.querySelector("input[name=outcome][value=" + keys[k] + "]");
        if (radio) { radio.checked = true; sync(); if (keys[k] === "wrong") { var r = form.querySelector("select[name=reason]"); if (r) r.focus(); } }
        e.preventDefault();
      } else if (k === "enter") {
        // Enter saves only from the page itself or a verdict option; on a link or button it keeps its own meaning.
        var t = e.target;
        if (t === document.body || t === document.documentElement || (t.name === "outcome" && t.type === "radio")) { form.requestSubmit(); e.preventDefault(); }
      } else if (k === "n" && !e.shiftKey && form.dataset.next) { window.location = form.dataset.next; }
    });
  }
  // Company statements: persistent line filter (all / mapped / unmapped / excluded / differs) and jump bar.
  var bar = document.querySelector("[data-line-filter-bar]");
  if (bar) {
    var STORE = "rv-line-filter";
    var serverFilter = bar.dataset.serverFilter || "all";
    var sections = Array.prototype.slice.call(document.querySelectorAll(".rv-statement"));
    var chips = Array.prototype.slice.call(bar.querySelectorAll("[data-filter]"));
    function rowMatches(row, f) {
      var st = row.dataset.status;
      if (f === "all") return true;
      if (st === "heading") return false;
      if (f === "differs") return !!row.querySelector(".rv-td-differs");
      return st === f;
    }
    var counts = {mapped: 0, unmapped: 0, excluded: 0, differs: 0};
    document.querySelectorAll(".rv-statement tbody tr").forEach(function (row) {
      ["mapped", "unmapped", "excluded", "differs"].forEach(function (f) { if (rowMatches(row, f)) counts[f]++; });
    });
    bar.querySelectorAll("[data-count]").forEach(function (el) { el.textContent = counts[el.dataset.count]; });
    function apply(f) {
      sections.forEach(function (sec) {
        var shown = 0;
        sec.querySelectorAll("tbody tr").forEach(function (row) {
          var ok = rowMatches(row, f); row.hidden = !ok; if (ok) shown++;
        });
        sec.hidden = shown === 0;  // a statement with no matching line folds away (its jump link dims)
        var link = bar.querySelector('.rv-jump a[href="#' + sec.id + '"]'); if (link) link.classList.toggle("is-empty", shown === 0);
      });
      chips.forEach(function (c) {
        var on = c.dataset.filter === f;
        c.classList.toggle("is-active", on);
        if (on) c.setAttribute("aria-current", "true"); else c.removeAttribute("aria-current");
      });
    }
    function store(f) { try { localStorage.setItem(STORE, f); } catch (err) { /* storage unavailable */ } }
    function stored() { try { return localStorage.getItem(STORE); } catch (err) { return null; } }
    if (chips.length) {
      var params = new URLSearchParams(window.location.search);
      var current = params.get("show") || stored() || "all";
      if (!chips.some(function (c) { return c.dataset.filter === current; })) current = "all";
      // The server already narrowed the rows for mapped / unmapped / excluded; only widen by reloading.
      if (serverFilter === "all" || serverFilter === current) apply(current);
      chips.forEach(function (c) {
        c.addEventListener("click", function (e) {
          var f = c.dataset.filter;
          store(f);
          if (serverFilter !== "all") return;  // the server narrowed the rows: follow the link to widen them
          e.preventDefault();
          apply(f);
          var p = new URLSearchParams(window.location.search); p.set("show", f);
          history.replaceState(null, "", "?" + p.toString() + window.location.hash);
        });
      });
    }
    // Anchored statements land below the sticky bar, whatever its height (it wraps on phones).
    function barHeight() { document.documentElement.style.setProperty("--rv-jump-h", bar.offsetHeight + "px"); }
    barHeight(); window.addEventListener("resize", barHeight);
    // Highlight the statement in view.
    var links = Array.prototype.slice.call(bar.querySelectorAll(".rv-jump a"));
    if ("IntersectionObserver" in window && links.length) {
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (en) {
          if (!en.isIntersecting) return;
          links.forEach(function (a) {
            var on = a.getAttribute("href") === "#" + en.target.id;
            a.classList.toggle("is-active", on);
            if (on) a.setAttribute("aria-current", "location"); else a.removeAttribute("aria-current");
          });
        });
      }, {rootMargin: "-20% 0px -70% 0px"});
      sections.forEach(function (s) { io.observe(s); });
    }
  }
})();
