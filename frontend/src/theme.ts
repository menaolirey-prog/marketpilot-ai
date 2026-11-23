export type Theme = "light" | "dark";

const KEY = "mp.theme";

function readStored(): Theme | null {
  try {
    const value = window.localStorage.getItem(KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null; // almacenamiento bloqueado: se usa la preferencia del sistema
  }
}

export function initialTheme(): Theme {
  return readStored() ?? (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
}

export function applyTheme(theme: Theme): void {
  document.documentElement.dataset["theme"] = theme;
}

export function persistTheme(theme: Theme): void {
  try {
    window.localStorage.setItem(KEY, theme);
  } catch {
    /* sin persistencia disponible: el cambio sigue valiendo en esta sesión */
  }
}
