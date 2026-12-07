// Tradaethrex dashboard: the only script. It reads nothing from the page's text and
// writes no HTML. It does two things:
// 1. The theme: dark by default, light on request, remembered in this browser only
//    (localStorage). Loaded in <head> without defer, so the theme is set before the
//    first paint. Without JavaScript the page stays dark and the switch stays hidden.
// 2. It stops a decision form from being sent twice by a double click.
// 3. The Research heatmap's detail card: on a tile's hover or keyboard focus it shows
//    the tile's data-* attributes (set by the server) as text, placed by a transform.
//    Without JavaScript each tile's <title> is the tooltip instead.
"use strict";
(function () {
  var KEY = "finaethrex-theme";
  var root = document.documentElement;

  function stored() {
    try {
      return window.localStorage.getItem(KEY);
    } catch (e) {
      return null; // storage blocked: the default theme
    }
  }

  function apply(theme) {
    root.setAttribute("data-theme", theme === "light" ? "light" : "dark");
  }

  apply(stored());

  document.addEventListener("DOMContentLoaded", function () {
    var toggle = document.getElementById("theme-toggle");
    if (toggle) {
      var sync = function () {
        var light = root.getAttribute("data-theme") === "light";
        // A toggle button: its label stays "Light theme", aria-pressed says if it is on.
        toggle.setAttribute("aria-pressed", light ? "true" : "false");
      };
      sync();
      toggle.hidden = false;
      toggle.addEventListener("click", function () {
        var next = root.getAttribute("data-theme") === "light" ? "dark" : "light";
        apply(next);
        try {
          window.localStorage.setItem(KEY, next);
        } catch (e) {
          // not remembered, still switched
        }
        sync();
      });
    }

    document.querySelectorAll("form[data-once]").forEach(function (form) {
      form.addEventListener("submit", function () {
        // Let this submission go out with its clicked button, then lock the form.
        window.setTimeout(function () {
          form.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
        }, 0);
      });
    });

    if (document.querySelector(".heat-tile")) heatTips();
  });

  function heatTips() {
    var tip = document.createElement("div");
    var head = document.createElement("strong");
    var value = document.createElement("p");
    var move = document.createElement("p");
    var pct = document.createElement("span");
    var period = document.createTextNode("");
    move.appendChild(pct);
    move.appendChild(period);
    tip.className = "heat-tip";
    tip.hidden = true;
    tip.setAttribute("aria-hidden", "true"); // the tile's accessible name says the same
    tip.appendChild(head);
    tip.appendChild(value);
    tip.appendChild(move);
    document.body.appendChild(tip);
    // the card replaces the native tooltip; the link keeps its aria-label
    document.querySelectorAll(".heat-tile > title").forEach(function (t) { t.remove(); });
    var current = null;

    function place(x, y) {
      var w = tip.offsetWidth, h = tip.offsetHeight;
      var left = x + 14 + w > window.innerWidth ? x - 14 - w : x + 14;
      var top = y + 14 + h > window.innerHeight ? y - 14 - h : y + 14;
      tip.style.transform = "translate(" + Math.max(4, left) + "px, " + Math.max(4, top) + "px)";
    }

    function show(a) {
      current = a;
      var band = a.getAttribute("class");
      head.textContent = a.dataset.symbol + (a.dataset.name ? " · " + a.dataset.name : "");
      value.textContent = "Market value " + a.dataset.value;
      pct.textContent = a.dataset.pct + " ";
      pct.className = /heat-up-/.test(band) ? "heat-rise" : /heat-down-/.test(band) ? "heat-fall" : "";
      period.nodeValue = a.dataset.move;
      tip.hidden = false;
    }

    function hide() {
      current = null;
      tip.hidden = true;
    }

    document.addEventListener("mouseover", function (e) {
      var a = e.target.closest && e.target.closest(".heat-tile");
      if (a) {
        if (a !== current) show(a);
        place(e.clientX, e.clientY);
      } else if (current) {
        hide();
      }
    });
    document.addEventListener("mousemove", function (e) {
      if (current) place(e.clientX, e.clientY);
    });
    document.addEventListener("focusin", function (e) {
      var a = e.target.closest && e.target.closest(".heat-tile");
      if (!a) return hide();
      show(a);
      var r = a.getBoundingClientRect();
      place(r.left + Math.min(r.width, 40), r.bottom - Math.min(r.height / 2, 20));
    });
    document.addEventListener("mouseout", function (e) {
      if (!e.relatedTarget && current) hide(); // the pointer left the window
    });
    document.addEventListener("focusout", hide);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") hide();
    });
    window.addEventListener("scroll", function () {
      if (current && document.activeElement !== current) hide();
    }, { passive: true });
  }
})();
