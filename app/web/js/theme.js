// Runs before first paint (loaded synchronously) so the chosen theme never flashes.
(function () {
  try {
    var t = localStorage.getItem("booth.theme");
    if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
  } catch (e) { /* storage unavailable: follow the system theme */ }
})();
