/* Show / Hide button on password boxes of the login and sign-up pages. Plain enhancement: without this file the boxes work as before. */
(function () {
  "use strict";
  function enhance(input) {
    if (input.getAttribute("data-showpass")) return;
    input.setAttribute("data-showpass", "1");
    var wrap = document.createElement("span");
    wrap.className = "pw-field";
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pw-toggle";
    btn.textContent = "Show";
    btn.setAttribute("aria-label", "Show password");
    btn.setAttribute("aria-pressed", "false");
    btn.addEventListener("click", function () {
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.textContent = show ? "Hide" : "Show";
      btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
      btn.setAttribute("aria-pressed", show ? "true" : "false");
    });
    wrap.appendChild(btn);
    // never leave a password showing when the page is left or restored from the back button
    window.addEventListener("pagehide", function () { input.type = "password"; btn.textContent = "Show"; btn.setAttribute("aria-pressed", "false"); });
  }
  Array.prototype.forEach.call(document.querySelectorAll('input[type="password"]'), enhance);
})();
