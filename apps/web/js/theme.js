// Runs before the page is drawn, so that the theme does not flash. Dark is the first choice of this application.
(() => {
  const root = document.documentElement;
  const dark = matchMedia("(prefers-color-scheme: dark)");
  window.applyTheme = () => {
    const choice = localStorage.getItem("theme");
    const theme = choice === "light" ? "light" : choice === "system" ? (dark.matches ? "dark" : "light") : "dark";
    if (root.dataset.theme === theme) return;
    root.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "light" ? "#ffffff" : "#04070e");
    window.dispatchEvent(new Event("themechange"));
  };
  window.applyTheme();
  dark.addEventListener("change", window.applyTheme);
})();
