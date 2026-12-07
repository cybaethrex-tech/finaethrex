// Tradaethrex dashboard: the only script. It reads nothing from the page's text and
// writes no HTML. It does two things:
// 1. The theme: dark by default, light on request, remembered in this browser only
//    (localStorage). Loaded in <head> without defer, so the theme is set before the
//    first paint. Without JavaScript the page stays dark and the switch stays hidden.
// 2. It stops a decision form from being sent twice by a double click.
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
  });
})();
