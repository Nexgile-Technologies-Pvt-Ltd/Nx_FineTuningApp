import type { MarkTone } from './types';

/**
 * The colours of the charts, for both themes. A canvas cannot read CSS, so they
 * are repeated here. palette.test.ts checks them against tokens.css and checks
 * that neighbours stay apart for people who are colour-blind.
 */
export interface Palette {
  surface: string;
  text: string;
  text2: string;
  grid: string;
  axis: string;
  /** In a fixed order. Never use a ninth: put the rest into "Other". */
  series: readonly string[];
  muted: string;
  tones: Record<Exclude<MarkTone, 'normal' | 'muted'>, string>;
}

const LIGHT: Palette = {
  surface: '#ffffff',
  text: '#191919',
  text2: '#5a5a57',
  grid: '#e2e2de',
  axis: '#b9b9b3',
  series: ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647'],
  muted: '#8f8f87',
  tones: { good: '#0b7a1e', warn: '#8f5a00', bad: '#c02a2b' },
};

const DARK: Palette = {
  surface: '#191919',
  text: '#efefef',
  text2: '#adadab',
  grid: '#353535',
  axis: '#5c5c5a',
  series: ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'],
  muted: '#83837d',
  tones: { good: '#53c556', warn: '#f2b84b', bad: '#f38b87' },
};

export type ChartTheme = 'light' | 'dark';

export function getPalette(theme: ChartTheme, moreContrast = false): Palette {
  const palette = theme === 'dark' ? DARK : LIGHT;
  if (!moreContrast) return palette;
  return { ...palette, text2: palette.text, axis: palette.text, grid: palette.axis };
}

/** The second signal for lines and dots, in the same fixed order as the colours. */
export const SHAPES = [
  'circle',
  'square',
  'triangle',
  'diamond',
  'ring',
  'triangleDown',
  'plus',
  'cross',
] as const;
export type Shape = (typeof SHAPES)[number];

export const DASHES: ReadonlyArray<readonly number[] | 'solid'> = [
  'solid',
  [7, 4],
  [2, 3],
  [10, 3, 2, 3],
  [5, 2],
  [2, 5],
  [12, 5],
  [5, 3, 1, 3],
];

/** SVG paths around 0,0 with a radius of 1. Used in the canvas and in the legend. */
export const SHAPE_PATHS: Record<Shape, string> = {
  circle: 'M-1 0A1 1 0 1 0 1 0A1 1 0 1 0 -1 0Z',
  square: 'M-0.88 -0.88H0.88V0.88H-0.88Z',
  triangle: 'M0 -1.1L1.05 0.8H-1.05Z',
  diamond: 'M0 -1.2L1.2 0L0 1.2L-1.2 0Z',
  ring: 'M-1 0A1 1 0 1 0 1 0A1 1 0 1 0 -1 0ZM-0.5 0A0.5 0.5 0 1 1 0.5 0A0.5 0.5 0 1 1 -0.5 0Z',
  triangleDown: 'M0 1.1L1.05 -0.8H-1.05Z',
  plus: 'M-0.35 -1.1H0.35V-0.35H1.1V0.35H0.35V1.1H-0.35V0.35H-1.1V-0.35H-0.35Z',
  cross: 'M-1 -0.6L-0.6 -1L0 -0.4L0.6 -1L1 -0.6L0.4 0L1 0.6L0.6 1L0 0.4L-0.6 1L-1 0.6L-0.4 0Z',
};

/** A mark with a meaning has its own shape, whatever its series is. */
export const TONE_SHAPES: Record<Exclude<MarkTone, 'normal' | 'muted'>, Shape> = {
  good: 'circle',
  warn: 'diamond',
  bad: 'cross',
};
