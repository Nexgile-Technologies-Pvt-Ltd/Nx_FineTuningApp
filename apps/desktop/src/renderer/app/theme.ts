/** The choice between light, dark and the setting of the system. */
import { useCallback, useEffect, useState } from 'react';
import type { Theme } from '../../preload/contract';

export type { Theme } from '../../preload/contract';

const KEY = 'nx.theme';

const isTheme = (value: unknown): value is Theme =>
  value === 'system' || value === 'light' || value === 'dark';

/** Only for a browser. In the app the main process keeps the choice and sets the colours. */
function readBrowserTheme(): Theme {
  const saved = localStorage.getItem(KEY);
  return isTheme(saved) ? saved : 'system';
}

function showInBrowser(theme: Theme): void {
  if (theme === 'system') delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
}

/** Call once before the first picture, so that the wrong colours never flash. */
export function startTheme(): void {
  if (!window.nx?.app) showInBrowser(readBrowserTheme());
}

export function useTheme(): [theme: Theme, choose: (theme: Theme) => void] {
  const [theme, setTheme] = useState<Theme>(() => (window.nx?.app ? 'system' : readBrowserTheme()));
  useEffect(() => {
    void window.nx?.app?.info().then((info) => setTheme(info.theme));
  }, []);
  const choose = useCallback((next: Theme) => {
    setTheme(next);
    if (window.nx?.app) {
      void window.nx.app.setTheme(next);
      return;
    }
    localStorage.setItem(KEY, next);
    showInBrowser(next);
  }, []);
  return [theme, choose];
}
