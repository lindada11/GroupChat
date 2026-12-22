import { useEffect, useState } from "react";

type Theme = "light" | "dark";
const THEME_KEY = "gc-theme-v2";

export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(
    () => {
      const saved = localStorage.getItem(THEME_KEY);
      // The workbench is optimized for long-running agent traces; start new
      // browsers in the dark reference theme while preserving an explicit
      // choice from an existing user.
      return saved === "dark" || saved === "light" ? saved : "dark";
    }
  );

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem(THEME_KEY, theme);
  }, [theme]);

  return [theme, () => setTheme((t) => (t === "dark" ? "light" : "dark"))];
}
