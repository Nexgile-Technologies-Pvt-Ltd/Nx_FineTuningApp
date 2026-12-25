import type { ReactElement } from 'react';

/** Our own small set, drawn on a 16 by 16 grid, so that no icon licence is needed. */
const PATHS = {
  add: 'M8 3v10M3 8h10',
  archive: 'M2.5 3h11v3h-11zM3.5 6v7h9V6M6.5 9h3',
  arrowDown: 'M8 3v10M4 9l4 4 4-4',
  arrowRight: 'M3 8h10M9 4l4 4-4 4',
  arrowUp: 'M8 13V3M4 7l4-4 4 4',
  attach:
    'M13 7.5 7.8 12.7a3 3 0 0 1-4.3-4.3L9 3a2 2 0 0 1 2.9 2.9L6.500 11.200a1 1 0 0 1-1.400-1.400L10 5',
  chart: 'M2.500 13.500h11M4.500 13V8.500M8 13V3.500M11.500 13V6.500',
  check: 'M3 8.500 6.500 12 13 4.500',
  chevronDown: 'M4 6l4 4 4-4',
  chevronLeft: 'M10 4 6 8l4 4',
  chevronRight: 'M6 4l4 4-4 4',
  close: 'M4 4l8 8M12 4l-8 8',
  cloud:
    'M5 12.500a3 3 0 0 1-.300-6A3.700 3.700 0 0 1 11.700 6.700 2.900 2.900 0 0 1 11.500 12.500z',
  computer: 'M2 3h12v8H2zM5.500 13.500h5M8 11v2.500',
  copy: 'M5.500 5.500h8v8h-8zM10.500 5.500v-3h-8v8h3',
  document: 'M4 2h5l3 3v9H4zM9 2v3h3',
  download: 'M8 2.500v8M4.500 7 8 10.500 11.500 7M3 13.500h10',
  edit: 'M3 13l.700-3L10.500 3.200l2.300 2.300L6 12.300z',
  folder: 'M2 4h4l1.500 1.500H14V13H2z',
  home: 'M2.500 7.500 8 3l5.500 4.500M4 6.500V13h8V6.500',
  jobs: 'M2.500 4h11M2.500 8h11M2.500 12h7',
  menu: 'M2.500 4.500h11M2.500 8h11M2.500 11.500h11',
  minus: 'M3 8h10',
  more: 'M3.500 8h.01M8 8h.01M12.500 8h.01',
  moon: 'M13 9.500A5.500 5.500 0 1 1 6.500 3a4.500 4.500 0 0 0 6.500 6.500z',
  pause: 'M5.500 3.500v9M10.500 3.500v9',
  play: 'M5 3l8 5-8 5z',
  refresh: 'M13 8a5 5 0 1 1-1.500-3.600M13 2.500v3h-3',
  search: 'M7 11.500a4.500 4.500 0 1 0 0-9 4.500 4.500 0 0 0 0 9zM10.500 10.500 14 14',
  settings:
    'M8 10.200a2.200 2.200 0 1 0 0-4.400 2.200 2.200 0 0 0 0 4.400zM8 1.800v2M8 12.200v2M1.800 8h2M12.200 8h2M3.600 3.600 5 5M11 11l1.400 1.400M12.400 3.600 11 5M5 11l-1.400 1.400',
  sortNone: 'M5 6.500 8 3.500l3 3M5 9.500l3 3 3-3',
  sun: 'M8 10.500a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5zM8 1.500V3M8 13v1.500M1.500 8H3M13 8h1.500M3.400 3.400l1 1M11.600 11.600l1 1M12.600 3.400l-1 1M4.400 11.600l-1 1',
  table: 'M2.500 3h11v10h-11zM2.500 6.500h11M2.500 9.700h11M6.500 3v10',
  trash: 'M3 4.500h10M6 4.500V3h4v1.500M4.500 4.500l.500 8.500h6l.500-8.500M7 7v3.500M9 7v3.500',
  upload: 'M8 10.500v-8M4.500 6 8 2.500 11.500 6M3 13.500h10',
  // States. Each has its own outline, so the shape alone tells them apart.
  stateGood: 'M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12zM5.300 8.200l1.900 1.900 3.500-3.800',
  stateWarn: 'M8 2 14.500 13.500h-13zM8 6.500v3.300M8 11.700h.01',
  stateBad:
    'M5.500 2h5L14 5.500v5L10.500 14h-5L2 10.500v-5zM5.800 5.800l4.400 4.400M10.200 5.800l-4.400 4.400',
  stateInfo: 'M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12zM8 7.500V11M8 5.200h.01',
  stateRunning: 'M8 2a6 6 0 1 0 6 6M8 5v3.300l2.200 1.300',
  stateWaiting: 'M4.500 2h7M4.500 14h7M5 2c0 3.500 6 4.500 6 12M11 2c0 3.500-6 4.500-6 12',
  stateOff: 'M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12zM4 12l8-8',
  stateNone: 'M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12z',
  statePaused: 'M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12zM6.500 6v4M9.500 6v4',
  stateStale: 'M13 8a5 5 0 1 1-1.500-3.600M13 2.500v3h-3M8 5.500V8l1.500 1',
} as const;

export type IconName = keyof typeof PATHS;

export const iconNames = Object.keys(PATHS) as IconName[];

/** An icon never speaks for itself: put words beside it, or a label on its button. */
export function Icon(props: { name: IconName; className?: string }): ReactElement {
  return (
    <svg
      className={props.className ? `nx-icon ${props.className}` : 'nx-icon'}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={PATHS[props.name]} />
    </svg>
  );
}
