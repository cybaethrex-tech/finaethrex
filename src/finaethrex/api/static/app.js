// Finaethrex dashboard: the only script. It reads nothing from the page's text and
// writes no HTML. It stops a decision form from being sent twice by a double click.
"use strict";
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll("form[data-once]").forEach(function (form) {
    form.addEventListener("submit", function () {
      // Let this submission go out with its clicked button, then lock the form.
      window.setTimeout(function () {
        form.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
      }, 0);
    });
  });
});
