/** Quality, drift, share of the traffic and net savings of a model line, on one time axis (VIS-13). */
import type { Schemas } from '@nexgile/api-client';
import {
  Button,
  formatDate,
  formatDateTime,
  formatNumber,
  formatShare,
  KeyValueList,
  Notice,
  plural,
} from '@nexgile/ui';
import {
  defineTimeline,
  type Mark,
  type Moment,
  type MomentKind,
  type OpenedMark,
  type Plot,
  type Series,
  type TimelinePanel,
  type TimelineSpec,
} from '@nexgile/ui/charts';
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { digitsFor, micros, money, moneyIn } from '../home-words';
import {
  alsoChanged,
  DAY,
  isEmpty,
  type LineChange,
  mostImportant,
  shareIn,
  time,
  type Timeline,
} from './compare';

const DAYS = { label: 'Day (UTC)', kind: 'time', days: true } as const;
/** The kit has eight colours that stay apart. The oldest versions share a grey one. */
const COLOURS = 7;

/** The icons are those of the menu entries of the same things. */
export const KINDS: readonly MomentKind[] = [
  { id: 'version', label: 'Versions', icon: 'archive' },
  { id: 'move', label: 'Moves of traffic', icon: 'arrowRight' },
  { id: 'policy', label: 'Policies', icon: 'check' },
  { id: 'price', label: 'Prices', icon: 'table' },
  { id: 'documents', label: 'Documents', icon: 'document' },
  { id: 'measure', label: 'What we compare with', icon: 'search' },
];

/** "24 points" */
export const points = (share: number): string =>
  `${formatNumber(share * 100, { maximumFractionDigits: 0 })} points`;

const dayOf = (iso: string): string => formatDate(iso.slice(0, 10));
const lastDay = (until: string): number => time(until) - DAY;

function versionsIn({ versions, quality, traffic }: Timeline) {
  const seen = new Set<string | null>([
    ...quality.days.map((day) => day.version_id),
    ...traffic.days.flatMap((day) => day.versions.map((one) => one.version_id)),
  ]);
  const known = versions.filter((one) => seen.has(one.id));
  // A version keeps its colour in every panel. What is deleted still answered then.
  const gone = [...seen].filter((id) => !versions.some((one) => one.id === id));
  const all = [
    ...gone.map((id) => ({ id, name: id === null ? 'no version named' : 'a deleted version' })),
    ...known,
  ];
  return all.map(({ id, name }, index) => {
    const place = index - Math.max(0, all.length - COLOURS);
    return { id, name, style: place < 0 ? { muted: true } : { colour: place } };
  });
}

function qualityPlot(data: Timeline): Plot {
  const series = versionsIn(data).flatMap(({ id, name, style }): Series[] => {
    const days = data.quality.days.filter((day) => day.version_id === id);
    if (days.length === 0) return [];
    const marks = days.map((day, index): Mark => {
      const other = index > 0 && days[index - 1]?.group !== day.group;
      return {
        id: `${id} ${day.until}`,
        x: lastDay(day.until),
        y: day.rate,
        low: day.low,
        high: day.high,
        count: day.size,
        ...(day.state === 'changed' ? { tone: 'bad' } : {}),
        ...(other
          ? { apart: true, note: 'judged in another way from here on' }
          : day.rate === null
            ? { note: 'no value' }
            : day.state === 'changed'
              ? { note: 'clearly worse' }
              : {}),
      };
    });
    return [{ id: String(id), name, marks, ...style }];
  });
  return {
    kind: 'line',
    x: DAYS,
    y: { label: 'As good as the reference', kind: 'number', format: formatShare },
    counted: ['scored answer', 'scored answers'],
    showCounts: true,
    series,
  };
}

function driftPlot(data: Timeline): Plot {
  return {
    kind: 'line',
    x: DAYS,
    y: { label: 'Largest clear change', kind: 'number', format: points, domain: [0, 0.2] },
    counted: ['request', 'requests'],
    series: [
      {
        id: 'drift',
        name: 'Largest clear change',
        muted: true,
        marks: data.drift.days.map((day, index, all) => ({
          id: day.until,
          x: lastDay(day.until),
          y: day.change,
          count: day.size,
          ...(index > 0 && all[index - 1]?.group !== day.group ? { apart: true } : {}),
          ...(day.state === 'expected' ? { note: 'expected' } : {}),
          ...(day.change === null ? { note: 'no value' } : {}),
        })),
      },
    ],
  };
}

function trafficPlot(data: Timeline): Plot {
  const { days } = data.traffic;
  const answered = new Set(days.flatMap((day) => day.versions.map((one) => one.version_id)));
  return {
    kind: 'bar',
    stacked: true,
    x: DAYS,
    y: { label: 'Share of the requests', kind: 'number', format: formatShare, domain: [0, 1] },
    counted: ['request', 'requests'],
    series: versionsIn(data)
      .filter((version) => answered.has(version.id))
      .map(({ id, name, style }) => ({
        id: String(id),
        name,
        ...style,
        marks: days.map((day) => {
          const own = day.versions.find((one) => one.version_id === id)?.requests ?? 0;
          return {
            id: day.start,
            x: time(day.start),
            y: day.requests > 0 ? own / day.requests : null,
            count: own,
          };
        }),
      })),
  };
}

function savingsPlot(data: Timeline): Plot {
  const { days } = data.savings;
  const largest = Math.max(0, ...days.map((day) => Math.abs(micros(day.saving))));
  const currency = days.find((day) => day.saving)?.saving?.currency ?? 'USD';
  const digits = digitsFor(largest);
  return {
    kind: 'bar',
    x: DAYS,
    y: {
      label: 'Net savings of the day',
      kind: 'number',
      format: (amount) =>
        moneyIn(digits, { currency, amount_micros: String(Math.round(amount * 1e6)) }),
    },
    counted: ['compared request', 'compared requests'],
    series: [
      {
        id: 'savings',
        name: 'Net savings',
        muted: true,
        marks: days.map((day) => ({
          id: day.start,
          x: time(day.start),
          y: day.saving ? micros(day.saving) / 1e6 : null,
          count: day.compared,
        })),
      },
    ],
  };
}

function Missing({ what }: { what: Schemas['Nothing'] }) {
  return (
    <p>
      {what.reason} {what.next_step}{' '}
      {what.screen_path && <Link to={what.screen_path}>Open the page for it</Link>}
    </p>
  );
}

type Part = Pick<Timeline['quality'], 'begins' | 'nothing'>;
const around = ({ begins, nothing }: Part): Pick<TimelinePanel, 'begins' | 'nothing'> => ({
  begins: begins ? { at: time(begins.at), why: begins.reason } : null,
  nothing: nothing ? <Missing what={nothing} /> : null,
});

export function panelsOf(data: Timeline): TimelinePanel[] {
  return [
    {
      id: 'quality',
      title: 'Quality',
      about: 'Live answers as good as those of the reference. The small numbers: scored answers.',
      plot: qualityPlot(data),
      ...around(data.quality),
    },
    {
      id: 'drift',
      title: 'Drift',
      about: 'The largest clear change in what people ask, against the start.',
      plot: driftPlot(data),
      ...around(data.drift),
    },
    {
      id: 'traffic',
      title: 'Share of traffic',
      about: 'Requests of the project that this model line answered, by version.',
      plot: trafficPlot(data),
      ...around(data.traffic),
    },
    {
      id: 'savings',
      title: 'Net savings',
      about: `For each day, against ${data.savings.baseline ?? 'the baseline'}. GPU hours are taken off.`,
      plot: savingsPlot(data),
      ...around(data.savings),
    },
  ];
}

const nameOf = ({ versions }: Timeline, id: string | null): string =>
  versions.find((one) => one.id === id)?.name ?? 'A deleted version';

export function headlineOf(data: Timeline): ReturnType<TimelineSpec<Timeline>['headline']> {
  const found = mostImportant(data);
  const last = data.quality.days.findLast((day) => day.rate !== null);
  const now = last
    ? `${formatShare(last.rate)} of ${plural(last.size, 'scored live answer', 'scored live answers')} are as good as those of the reference`
    : null;
  if (!found || found.quality.verdict === 'missing' || found.quality.verdict === 'other_judge') {
    if (now) return { finding: now, action: null, tone: 'info' };
    return isEmpty(data)
      ? { finding: 'There is no data to show yet.', action: null, tone: 'quiet' }
      : {
          finding: 'Nobody knows how good the live answers are',
          action: data.quality.nothing?.next_step ?? null,
          tone: 'info',
        };
  }
  const { change, periods, quality } = found;
  const [a, b] = [quality.a, quality.b].map((it) => formatShare(it ? it.passed / it.total : null));
  const since = `after “${change.title}” on ${dayOf(change.at)}`;
  if (quality.verdict === 'unclear') {
    return {
      finding: `No clear difference in the quality ${since}: ${b}, and it was ${a}`,
      action: null,
      tone: 'info',
    };
  }
  const others = alsoChanged(data, periods, change).length;
  const also =
    others > 0
      ? ` ${plural(others, 'other change lies', 'other changes lie')} in the same days.`
      : '';
  return quality.verdict === 'lower'
    ? {
        finding: `The quality fell from ${a} to ${b} ${since}`,
        action: `Open this change, and decide whether to go back.${also}`,
        tone: 'bad',
      }
    : { finding: `The quality rose from ${a} to ${b} ${since}`, action: null, tone: 'good' };
}

function behind(panel: TimelinePanel, { mark, index, series }: OpenedMark, data: Timeline) {
  const page = (to: string, label: string): { label: string; value: ReactNode } => ({
    label: 'More',
    value: <Link to={to}>{label}</Link>,
  });
  if (panel.id === 'quality') {
    const day = data.quality.days.find((one) => `${one.version_id} ${one.until}` === mark.id);
    if (!day) return null;
    return (
      <KeyValueList
        items={[
          { label: 'Version', value: nameOf(data, day.version_id) },
          { label: 'Days', value: `${dayOf(day.since)} to ${formatDate(isoDay(day.until))}` },
          { label: 'As good as the reference', value: `${day.good} of ${day.size} scored answers` },
          { label: 'Without a score', value: formatNumber(day.not_scored) },
          { label: 'What it says', value: day.reason },
          page(`/monitoring/lines/${data.line_id}/traffic`, 'Open the live traffic'),
        ]}
      />
    );
  }
  if (panel.id === 'drift') {
    const day = data.drift.days[index];
    return (
      day && (
        <KeyValueList
          items={[
            { label: 'Days', value: `${dayOf(day.since)} to ${formatDate(isoDay(day.until))}` },
            { label: 'Requests', value: formatNumber(day.size) },
            { label: 'What it says', value: day.reason },
            page(`/monitoring/lines/${data.line_id}/traffic`, 'Open the live traffic'),
          ]}
        />
      )
    );
  }
  if (panel.id === 'traffic') {
    const day = data.traffic.days[index];
    return (
      day && (
        <KeyValueList
          items={[
            { label: 'Day (UTC)', value: dayOf(day.start) },
            { label: 'Requests of the project', value: formatNumber(day.requests) },
            ...day.versions.map((one) => ({
              label: `Answered by ${series.id === one.version_id ? series.name : nameOf(data, one.version_id)}`,
              value: formatNumber(one.requests),
            })),
            page('/router/log', 'Open the decision log'),
          ]}
        />
      )
    );
  }
  const day = data.savings.days[index];
  return (
    day && (
      <KeyValueList
        items={[
          { label: 'Day (UTC)', value: dayOf(day.start) },
          { label: 'Net savings', value: money(day.saving) },
          {
            label: `With ${data.savings.baseline ?? 'the baseline'}`,
            value: money(day.would_cost),
          },
          { label: 'What it cost', value: money(day.did_cost) },
          { label: 'Compared requests', value: `${day.compared} of ${day.requests}` },
          page('/', 'Open the savings on the home page'),
        ]}
      />
    )
  );
}

/** The last day of a stretch whose end is not included. */
const isoDay = (until: string): string => new Date(lastDay(until)).toISOString().slice(0, 10);

/** What a change says about itself, and the way to its page. */
export function ChangeFacts(props: { change: LineChange; onCompare?: (() => void) | undefined }) {
  const { change, onCompare } = props;
  const items: Array<{ label: string; value: ReactNode }> = [];
  if (change.detail) items.push({ label: 'Details', value: change.detail });
  if (change.reason) items.push({ label: 'Why', value: <span dir="auto">{change.reason}</span> });
  if (change.by) items.push({ label: 'By', value: <span dir="auto">{change.by}</span> });
  if (change.recorded_at) {
    items.push({ label: 'Entered', value: formatDateTime(change.recorded_at) });
  }
  return (
    <>
      {items.length > 0 && <KeyValueList items={items} />}
      <p className="projects-change-ways">
        <Link to={change.screen_path}>{change.screen_label}</Link>
        {onCompare && (
          <Button size="small" onClick={onCompare}>
            Compare before and after
          </Button>
        )}
      </p>
    </>
  );
}

/** `onCompare` puts the days before and after a change side by side. */
export function timelineChart(onCompare: (change: LineChange) => void): TimelineSpec<Timeline> {
  const changeOf = (data: Timeline, moment: Moment) =>
    data.changes.find((one) => one.id === moment.id);
  return defineTimeline<Timeline>({
    id: 'line-over-time',
    question: 'How does this model line do over time, and what changed?',
    headline: headlineOf,
    source: (data, span) => ({
      name: `Live traffic of ${data.line_name}, and the activity log`,
      datasetVersion: null,
      timeRange: { from: data.since, to: data.until },
      sampleSize: shareIn(data, span).line,
      unit: ['request answered by this model line', 'requests answered by this model line'],
      madeUp: data.is_sample_data,
      sampleNote: [
        'All days are whole days in UTC. Today is not over, so it has no numbers yet.',
        'Each point of the quality and the drift holds the 7, 14 or 28 days up to its day.',
        ...(data.savings.notes ?? []),
        ...(data.left_out_changes
          ? ['There are more changes than fit here. The activity log has all of them.']
          : []),
      ],
    }),
    // Up to the end of today, so that a change of today has its place.
    range: ({ since, until }) => ({
      from: time(since),
      to: Math.ceil(time(until) / DAY) * DAY,
    }),
    panels: panelsOf,
    kinds: KINDS,
    moments: (data) =>
      data.changes.map((one) => ({
        id: one.id,
        at: time(one.at),
        kind: one.kind,
        title: one.title,
        short: one.kind === 'version' && one.version_id ? nameOf(data, one.version_id) : undefined,
      })),
    behind,
    happened: (moment, data, close) => {
      const change = changeOf(data, moment);
      return change ? (
        <ChangeFacts
          change={change}
          onCompare={() => {
            close();
            onCompare(change);
          }}
        />
      ) : (
        <Notice tone="info" title="This change is not in the list any more" />
      );
    },
  });
}
