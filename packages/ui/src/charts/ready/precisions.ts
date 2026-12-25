/**
 * The same model in 16, 8 and 4 bits: what each build needs, how fast it is and what it gets right
 * (VIS-4). The module `evaluation` says which loss is more than chance, and nothing is judged here.
 */
import type { ReactNode } from 'react';
import { formatDateTime, formatMemory, formatNumber, formatShare } from '../../lib/format';
import { type ChartSpec, defineChart, type Headline, type Mark } from '../types';

export interface BuildScore {
  cases: number;
  passed: number;
  rate: number | null;
  low: number | null;
  high: number | null;
}

export type BuildDifference =
  'better' | 'worse' | 'no_clear_difference' | 'not_enough_cases' | 'not_comparable';

export interface BuildSlice {
  name: string;
  score: BuildScore;
  enough_cases: boolean;
  /** Its share minus that of the original on the same cases. Null for the original. */
  change: number | null;
  difference: BuildDifference | null;
}

export interface PrecisionBuild {
  version_id: string;
  /** "v3". */
  name: string;
  bits: number;
  method: string | null;
  is_original: boolean;
  /** Only `tested` has scores. All tested builds answered the same cases. */
  state: 'tested' | 'testing' | 'not_tested' | 'other_test' | 'failed';
  /** Why there is no score. */
  reason: string | null;
  score: BuildScore | null;
  difference: BuildDifference | null;
  change: number | null;
  slices: readonly BuildSlice[];
  memory: { bytes: number; isMeasured: boolean } | null;
  speed: { tokensPerSecond: number; device: string; measuredAt: string } | null;
}

export interface PrecisionData {
  /** The original first, then fewer bits. */
  builds: readonly PrecisionBuild[];
  /** With its version: "Claims questions, version 3". Null as long as nothing was tested. */
  testSet: string | null;
  madeUp: boolean;
}

/** The first row of the scores. No category has this name, because a name is never empty. */
export const ALL_CASES = 'All cases';

const NO_SCORE: Record<PrecisionBuild['state'], string> = {
  tested: 'no result',
  testing: 'tested now',
  not_tested: 'not tested',
  other_test: 'tested with other cases',
  failed: 'test failed',
};

export const bitsOf = (build: Pick<PrecisionBuild, 'bits'>) => `${build.bits} bits`;

/** "v5 in 4 bits", in a sentence. */
const inBits = (build: PrecisionBuild) => `${build.name} in ${bitsOf(build)}`;

/** "4 bits, v5", on an axis. */
export const nameOf = (build: Pick<PrecisionBuild, 'bits' | 'name'>) =>
  `${bitsOf(build)}, ${build.name}`;

export interface SliceLoss {
  build: PrecisionBuild;
  slice: BuildSlice;
  /** How many of 100 cases fewer pass, as a share: 0.23. */
  loss: number;
}

/**
 * The category that lost most in a smaller build. A loss that is more than chance goes before
 * every other one, whatever its size. A category with too few cases is never named.
 */
export function mostLost(
  builds: readonly PrecisionBuild[],
): (SliceLoss & { isClear: boolean }) | null {
  const losses = builds.flatMap((build) =>
    build.is_original || build.state !== 'tested'
      ? []
      : build.slices.flatMap((slice) =>
          slice.change !== null &&
          slice.change < 0 &&
          (slice.difference === 'worse' || slice.difference === 'no_clear_difference')
            ? [{ build, slice, loss: -slice.change, isClear: slice.difference === 'worse' }]
            : [],
        ),
  );
  return (
    losses.toSorted((a, b) => Number(b.isClear) - Number(a.isClear) || b.loss - a.loss)[0] ?? null
  );
}

const before = (loss: SliceLoss) => formatShare((loss.slice.score.rate ?? 0) + loss.loss);

function scoresHeadline({ builds }: PrecisionData): Headline {
  const original = builds.find((build) => build.is_original);
  const smaller = builds.filter((build) => !build.is_original);
  const tested = smaller.filter((build) => build.state === 'tested');
  const missing = smaller.filter((build) => build.state !== 'tested');
  if (original?.state !== 'tested') {
    return {
      finding: `Nobody can say what the smaller builds lose, because ${original?.name ?? 'the original'} was not tested`,
      action: `Test ${original?.name ?? 'the original'} with the same cases.`,
      tone: 'warn',
    };
  }
  if (tested.length === 0) {
    return {
      finding: 'No smaller build has answered the same cases as the original yet',
      action: `Test ${missing.map((build) => build.name).join(' and ')} before anyone uses ${missing.length === 1 ? 'it' : 'them'}.`,
      tone: 'warn',
    };
  }
  const rest =
    missing.length > 0 ? `Test ${missing.map((build) => build.name).join(' and ')} too.` : null;
  const lost = mostLost(tested);
  if (lost?.isClear) {
    const { build, slice } = lost;
    return {
      finding: `“${slice.name}” loses most: ${formatShare(slice.score.rate)} of the cases pass in ${bitsOf(build)}, instead of ${before(lost)} in ${bitsOf(original)}`,
      action: `Read these cases before ${build.name} answers them for anybody.${rest ? ` ${rest}` : ''}`,
      tone: 'bad',
    };
  }
  const worse = tested.find((build) => build.difference === 'worse');
  const chance = lost
    ? `“${lost.slice.name}” in ${bitsOf(lost.build)} loses most, ${formatShare(lost.slice.score.rate)} instead of ${before(lost)}, but that can be chance`
    : 'no category passes fewer cases';
  if (worse) {
    return {
      finding: `In ${bitsOf(worse)} fewer cases pass, ${formatShare(worse.score?.rate)} instead of ${formatShare(original.score?.rate)}. No single category explains it: ${chance}`,
      action: `Add cases for the categories that matter, and test ${worse.name} again.`,
      tone: 'warn',
    };
  }
  return {
    finding: `No category clearly loses in a smaller build: ${chance}`,
    action: rest,
    tone: missing.length > 0 ? 'info' : 'good',
  };
}

function scoreMark(
  name: string,
  build: PrecisionBuild,
  slice: Omit<BuildSlice, 'name'> | null,
): Mark {
  if (build.state !== 'tested' || !slice || slice.score.rate === null) {
    const words = slice ? 'no result' : NO_SCORE[build.state];
    return { id: name, x: name, y: null, label: words, note: words };
  }
  const { score, difference } = slice;
  const rate = formatShare(score.rate);
  const mark = {
    id: name,
    x: name,
    y: score.rate,
    low: score.low,
    high: score.high,
    count: score.cases,
  };
  // Words, and no colour: the colour already says which build it is.
  if (!slice.enough_cases || difference === 'not_enough_cases') {
    return { ...mark, label: `${rate}, few cases`, note: 'too few cases to judge' };
  }
  if (difference === 'worse') {
    return { ...mark, label: `${rate}, worse`, note: 'clearly fewer than in the original' };
  }
  if (difference === 'better') {
    return { ...mark, label: `${rate}, better`, note: 'clearly more than in the original' };
  }
  return { ...mark, label: rate };
}

/** The names of all categories, the one that lost most first. */
function categories(builds: readonly PrecisionBuild[]): string[] {
  const worst = new Map<string, number>();
  for (const build of builds) {
    for (const slice of build.slices) {
      worst.set(slice.name, Math.min(worst.get(slice.name) ?? 0, slice.change ?? 0));
    }
  }
  return [...worst].toSorted((a, b) => a[1] - b[1]).map(([name]) => name);
}

export interface OpenedBuild {
  build: PrecisionBuild;
  /** Null for all cases. */
  slice: string | null;
}

export function precisionScoresChart(
  behind: (opened: OpenedBuild) => ReactNode,
): ChartSpec<PrecisionData> {
  return defineChart<PrecisionData>({
    id: 'precision-scores',
    question: 'What does a smaller build get wrong that the original got right?',
    headline: scoresHeadline,
    source: ({ builds, testSet, madeUp }) => {
      const tested = builds.filter((build) => build.state === 'tested');
      const few = new Set(
        tested.flatMap((build) =>
          build.slices.filter((it) => !it.enough_cases).map((it) => it.name),
        ),
      );
      return {
        name: `Tests of ${tested.map((build) => build.name).join(', ') || 'no build'}`,
        datasetVersion: testSet,
        timeRange: null,
        sampleSize: tested[0]?.score?.cases ?? 0,
        unit: ['case', 'cases'],
        madeUp,
        sampleNote: [
          'Every build answered the same cases',
          ...(few.size > 0 ? [`Too few cases to judge: ${[...few].join(', ')}`] : []),
        ],
      };
    },
    plot: ({ builds }) => {
      const names = categories(builds);
      return {
        kind: 'interval',
        horizontal: true,
        x: { label: 'Category', kind: 'category' },
        y: {
          label: 'Share of cases that pass',
          kind: 'number',
          domain: [0, 1],
          format: (share) => formatShare(share),
        },
        counted: ['case', 'cases'],
        series: builds.map((build) => ({
          id: build.version_id,
          name: nameOf(build),
          marks: [
            scoreMark(
              ALL_CASES,
              build,
              build.score && {
                score: build.score,
                enough_cases: true,
                change: build.change,
                difference: build.difference,
              },
            ),
            ...names.map((name) =>
              scoreMark(name, build, build.slices.find((it) => it.name === name) ?? null),
            ),
          ],
        })),
      };
    },
    behind: ({ series, mark, index }, { builds }) => {
      const build = builds.find((it) => it.version_id === series.id);
      return build ? behind({ build, slice: index === 0 ? null : String(mark.x) }) : null;
    },
  });
}

// --- Memory and speed -----------------------------------------------------------------------------

/** The axis counts in these, so that its numbers are round. */
const GB = 1024 ** 3;

const less = (value: number, than: number) => formatShare(1 - value / than);

export function precisionMemoryChart(
  behind: (build: PrecisionBuild) => ReactNode,
): ChartSpec<PrecisionData> {
  return defineChart<PrecisionData>({
    id: 'precision-memory',
    question: 'How much memory does each build need?',
    headline: ({ builds }) => {
      const known = builds.flatMap((build) =>
        build.memory ? [{ build, bytes: build.memory.bytes }] : [],
      );
      const least = known.toSorted((a, b) => a.bytes - b.bytes)[0];
      const original = known.find(({ build }) => build.is_original);
      if (!least) return { finding: 'Nobody knows the memory yet', action: null, tone: 'quiet' };
      const words = `${inBits(least.build)} needs the least memory: ${formatMemory(least.bytes)}`;
      return {
        finding:
          original && original.bytes > least.bytes
            ? `${words}, ${less(least.bytes, original.bytes)} less than the original`
            : words,
        action: null,
        tone: 'info',
      };
    },
    source: ({ builds, madeUp }) => ({
      name: `Builds of ${builds[0]?.name ?? 'a version'}`,
      datasetVersion: null,
      timeRange: null,
      sampleSize: builds.filter((build) => build.memory).length,
      unit: ['build', 'builds'],
      madeUp,
      ...(builds.some((build) => build.memory && !build.memory.isMeasured)
        ? { sampleNote: 'A calculated value comes from the size of the weights, not from a GPU' }
        : {}),
    }),
    plot: ({ builds }) => ({
      kind: 'bar',
      horizontal: true,
      x: { label: 'Build', kind: 'category' },
      y: {
        label: 'Memory',
        kind: 'number',
        format: (gigabytes) => formatMemory(gigabytes * GB),
        scale: 'linear',
      },
      series: [
        {
          id: 'memory',
          name: 'Memory',
          marks: builds.map(
            (build): Mark => ({
              id: build.version_id,
              x: nameOf(build),
              y: build.memory && build.memory.bytes / GB,
              label: build.memory
                ? `${formatMemory(build.memory.bytes)}, ${build.memory.isMeasured ? 'measured' : 'calculated'}`
                : 'not known',
              ...(build.memory?.isMeasured === false
                ? { tone: 'muted', note: 'calculated, not measured' }
                : {}),
            }),
          ),
        },
      ],
    }),
    behind: ({ index }, { builds }) => {
      const build = builds[index];
      return build ? behind(build) : null;
    },
  });
}

/** Speeds from different devices say more about the devices than about the builds. */
export function speedDevices(builds: readonly PrecisionBuild[]): string[] {
  return [...new Set(builds.flatMap((build) => (build.speed ? [build.speed.device] : [])))];
}

const perSecond = (value: number) =>
  `${formatNumber(value, { maximumFractionDigits: value < 10 ? 1 : 0 })} tokens per second`;

export function precisionSpeedChart(
  behind: (build: PrecisionBuild) => ReactNode,
): ChartSpec<PrecisionData> {
  return defineChart<PrecisionData>({
    id: 'precision-speed',
    question: 'How fast does each build answer?',
    headline: ({ builds }) => {
      const devices = speedDevices(builds);
      if (devices.length > 1) {
        return {
          finding: `These speeds cannot be ranked, because they were measured on ${devices.length} different devices`,
          action: 'Measure all builds on the same device.',
          tone: 'warn',
        };
      }
      const known = builds.flatMap((build) =>
        build.speed ? [{ build, speed: build.speed.tokensPerSecond }] : [],
      );
      const fastest = known.toSorted((a, b) => b.speed - a.speed)[0];
      if (!fastest) return { finding: 'No speed was measured yet', action: null, tone: 'quiet' };
      const words = perSecond(fastest.speed);
      return {
        finding:
          known.length === 1
            ? `${inBits(fastest.build)} writes ${words} on ${devices[0]}`
            : `${inBits(fastest.build)} was the fastest on ${devices[0]}: ${words}`,
        action: null,
        tone: 'info',
      };
    },
    source: ({ builds, madeUp }) => {
      const at = builds
        .flatMap((build) => (build.speed ? [build.speed.measuredAt] : []))
        .toSorted();
      const [from, to] = [at[0], at.at(-1)];
      return {
        name: `Builds of ${builds[0]?.name ?? 'a version'}`,
        datasetVersion: null,
        timeRange: from && to ? { from, to } : null,
        sampleSize: at.length,
        unit: ['measurement', 'measurements'],
        madeUp,
      };
    },
    plot: ({ builds }) => {
      const isMixed = speedDevices(builds).length > 1;
      return {
        kind: 'bar',
        horizontal: true,
        x: { label: 'Build', kind: 'category' },
        y: {
          label: 'Tokens per second',
          kind: 'number',
          scale: 'linear',
          format: (value) => formatNumber(value, { maximumFractionDigits: 1 }),
        },
        series: [
          {
            id: 'speed',
            name: 'Speed',
            marks: builds.map((build): Mark => {
              const { speed } = build;
              const number = formatNumber(speed?.tokensPerSecond, { maximumFractionDigits: 1 });
              return {
                id: build.version_id,
                x: nameOf(build),
                y: speed?.tokensPerSecond ?? null,
                label: speed ? (isMixed ? `${number} on ${speed.device}` : number) : 'not measured',
                ...(speed
                  ? {
                      note: `on ${speed.device}, ${formatDateTime(speed.measuredAt)}`,
                      ...(isMixed ? { tone: 'muted' } : {}),
                    }
                  : {}),
              };
            }),
          },
        ],
      };
    },
    behind: ({ index }, { builds }) => {
      const build = builds[index];
      return build ? behind(build) : null;
    },
  });
}
