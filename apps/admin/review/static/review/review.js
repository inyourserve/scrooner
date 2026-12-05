// Reviewer Desk: company autocomplete and verdict keyboard shortcuts. No dependencies.
(function () {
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
      var tag = (e.target.tagName || "").toLowerCase();
      if (tag === "input" && e.target.type !== "radio" || tag === "textarea" || tag === "select" || e.metaKey || e.ctrlKey || e.altKey) return;
      var k = e.key.toLowerCase();
      if (keys[k]) {
        var radio = form.querySelector("input[name=outcome][value=" + keys[k] + "]");
        if (radio) { radio.checked = true; sync(); if (keys[k] === "wrong") { var r = form.querySelector("select[name=reason]"); if (r) r.focus(); } }
        e.preventDefault();
      } else if (k === "enter") { form.requestSubmit(); e.preventDefault(); }
      else if (k === "n" && form.dataset.next) { window.location = form.dataset.next; }
    });
  }
})();
