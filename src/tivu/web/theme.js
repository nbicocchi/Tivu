const THEMES = Object.freeze({LIGHT: "light", DARK: "dark"});
const THEME_KEY = "tivu-theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";

function savedTheme() {
  try {
    return window.localStorage.getItem(THEME_KEY);
  } catch {
    return null;
  }
}

export function initTheme() {
  const toggle = document.getElementById("theme");
  const media = window.matchMedia(DARK_QUERY);
  const saved = savedTheme();
  let preference = Object.values(THEMES).includes(saved) ? saved : null;

  // Follow the system until the user explicitly chooses a theme.
  const apply = () => {
    const theme = preference ?? (media.matches ? THEMES.DARK : THEMES.LIGHT);
    document.documentElement.dataset.theme = theme;
    toggle.checked = theme === THEMES.DARK;
  };

  toggle.addEventListener("change", () => {
    preference = toggle.checked ? THEMES.DARK : THEMES.LIGHT;
    apply();

    try {
      window.localStorage.setItem(THEME_KEY, preference);
    } catch {
      // Theme switching remains available when storage is blocked.
    }
  });
  media.addEventListener("change", apply);
  apply();
}
