/** The words for the groups of rows (FIT-13). */
import type { Schemas } from '@nexgile/api-client';
import { formatShare } from '@nexgile/ui';

export type Probe = Schemas['FitProbe'];
export type ProbeRow = Schemas['FitProbeRow'];
export type ProbeSetup = Schemas['FitProbeSetup'];
export type Mark = Schemas['FitProbeMark'];
export type Group = ProbeRow['group'];
export type Outcome = ProbeRow['answers'][number]['outcome'];

export const GROUPS: Record<Group, { label: string; means: string }> = {
  known: { label: 'Known', means: 'Every answer was right.' },
  partly: { label: 'Partly known', means: 'Some answers were right.' },
  unknown: { label: 'Unknown', means: 'No answer was right.' },
  refused: {
    label: 'Refused',
    means: 'The model declined to answer. This does not say what it knows.',
  },
  unchecked: { label: 'Not checked', means: 'Too few answers arrived or could be graded.' },
};
export const GROUP_ORDER = Object.keys(GROUPS) as Group[];

export const OUTCOMES: Record<Outcome, { label: string; tone: 'good' | 'bad' | 'warn' | 'quiet' }> =
  {
    right: { label: 'Right', tone: 'good' },
    wrong: { label: 'Wrong', tone: 'bad' },
    refused: { label: 'Refused', tone: 'warn' },
    undecided: { label: 'Not graded', tone: 'quiet' },
  };

export const percent = (value: number | null) => formatShare(value === null ? null : value / 100);
