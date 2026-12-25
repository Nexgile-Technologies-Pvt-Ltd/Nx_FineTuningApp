import { useSyncExternalStore } from 'react';

import type { ChartTheme } from './palette';

const QUERIES = ['(prefers-color-scheme: dark)', '(prefers-contrast: more)'];

function read(): string {
  if (typeof document === 'undefined') return 'light normal';
  const { dataset } = document.documentElement;
  const asks = (query: string) => typeof matchMedia === 'function' && matchMedia(query).matches;
  const theme = dataset['theme'] ?? (asks(QUERIES[0] as string) ? 'dark' : 'light');
  const more = dataset['contrast'] === 'more' || asks(QUERIES[1] as string);
  return `${theme === 'dark' ? 'dark' : 'light'} ${more ? 'more' : 'normal'}`;
}

function subscribe(changed: () => void): () => void {
  const observer = new MutationObserver(changed);
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-theme', 'data-contrast'],
  });
  const lists = typeof matchMedia === 'function' ? QUERIES.map((query) => matchMedia(query)) : [];
  for (const list of lists) list.addEventListener('change', changed);
  return () => {
    observer.disconnect();
    for (const list of lists) list.removeEventListener('change', changed);
  };
}

/** The theme that is shown now. An open chart changes its colours with it. */
export function useChartTheme(): { theme: ChartTheme; moreContrast: boolean } {
  const now = useSyncExternalStore(subscribe, read, () => 'light normal');
  const [theme, contrast] = now.split(' ');
  return { theme: theme as ChartTheme, moreContrast: contrast === 'more' };
}
