/* Runs first, from <head>: sets the theme before the first paint (no flash). External file because the CSP forbids inline scripts. */
(function () {
  var t = "system";
  try { t = localStorage.getItem("ccfree.theme") || "system"; } catch (e) { /* storage may be blocked */ }
  var dark = t === "dark" || (t === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
})();
