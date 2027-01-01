/*
  Map My Town: light and dark mode.
  Loaded in the <head> of index.html, before the page is drawn, so the page
  never flashes in the wrong colours. It only sets a label on <html>
  (data-theme="light" or "dark"); style.css holds the colours for each.
*/

// Where the choice is stored in the browser, and the computer's own setting.
const THEME_KEY = "theme";
const systemDark = window.matchMedia("(prefers-color-scheme: dark)");

// The theme the user chose with the button, or null to follow the computer.
// Reading can fail when the browser blocks storage; then nothing is saved.
let chosenTheme = null;
try {
  chosenTheme = localStorage.getItem(THEME_KEY);
} catch { /* storage is blocked: follow the computer */ }

// Puts the current theme on <html> and names the other one on the button.
// Called right away (before the button exists), when the page is ready, and
// after every change.
function applyTheme() {
  const theme = chosenTheme ?? (systemDark.matches ? "dark" : "light");
  document.documentElement.dataset.theme = theme;
  const button = document.getElementById("theme-toggle");
  if (button) button.textContent = theme === "dark" ? "Light mode" : "Dark mode";
}

// Button click: switches to the other theme and remembers it for next time.
function toggleTheme() {
  chosenTheme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  try {
    localStorage.setItem(THEME_KEY, chosenTheme);
  } catch { /* storage is blocked: the choice lasts until the page closes */ }
  applyTheme();
}

// Setup: set the theme now, connect the button once the page is ready, and
// follow the computer when its setting changes (unless the user chose one).
applyTheme();
systemDark.addEventListener("change", applyTheme);
document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("theme-toggle").addEventListener("click", toggleTheme);
  applyTheme();
});
