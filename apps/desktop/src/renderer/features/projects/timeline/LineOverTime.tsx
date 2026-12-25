/** The view "Over time" of a model line: its timeline, and two periods compared (VIS-13). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  Load,
  type Option,
  SampleDataNotice,
  SelectField,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { type Span, Timeline } from '@nexgile/ui/charts';
import { useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router';
import { engine } from '../../../app/engine';
import { useLiveReload } from '../../../app/live';
import type { Line } from '../words';
import { timelineChart } from './chart';
import { ComparePeriods, dayStart, isoDay, periodProblem } from './ComparePeriods';
import { aroundChange, DAY, isEmpty, mostImportant, type Periods, time } from './compare';

const LENGTHS = ['30', '90', '180', '366'] as const;
type Length = (typeof LENGTHS)[number];
const LENGTH_OPTIONS: Array<Option<Length>> = [
  { value: '30', label: '30 days' },
  { value: '90', label: '90 days' },
  { value: '180', label: '180 days' },
  { value: '366', label: 'A year' },
];

/** What adds a mark or a number. The traffic of today is not shown, so requests are not in here. */
const TOPICS = [
  'serving.route_changed',
  'router.rollout.changed',
  'router.policy.activated',
  'pricing.prices_changed',
  'sources.sync.finished',
  'monitoring.check',
];

/** "2026-11-07_2026-11-20", first and last day, so that a link shows the same comparison. */
const written = ({ from, to }: Span): string => `${isoDay(from)}_${isoDay(to - DAY)}`;

function read(text: string | null): Span | null {
  const [first, last] = (text ?? '').split('_').map(dayStart);
  return typeof first === 'number' && typeof last === 'number'
    ? { from: first, to: last + DAY }
    : null;
}

export function LineOverTime({ line }: { line: Line }) {
  const [query, setQuery] = useSearchParams();
  const length = LENGTHS.find((one) => one === query.get('days')) ?? '90';
  const timeline = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}/timeline', {
          params: { path: { line_id: line.id }, query: { days: Number(length) } },
          signal,
        }),
      ),
    [line.id, length],
  );
  useLiveReload(TOPICS, timeline.reload);

  const change = (values: Record<string, string>) =>
    setQuery(
      (old) => {
        const next = new URLSearchParams(old);
        for (const [name, value] of Object.entries(values)) next.set(name, value);
        return next;
      },
      { replace: true },
    );
  const [a, b] = [query.get('a'), query.get('b')];
  const wanted = useMemo(() => {
    const [first, second] = [read(a), read(b)];
    return first && second ? { a: first, b: second } : null;
  }, [a, b]);

  return (
    <div className="nx-stack">
      <Toolbar label="Which time">
        <SelectField
          label="Time"
          value={length}
          options={LENGTH_OPTIONS}
          onChange={(days) => change({ days })}
        />
      </Toolbar>
      <Load state={timeline} loadingLabel="Collecting what happened to this model line">
        {(data) => (
          <Collected
            data={data}
            wanted={wanted}
            onPeriods={(periods) => change({ a: written(periods.a), b: written(periods.b) })}
          />
        )}
      </Load>
    </div>
  );
}

function Collected(props: {
  data: Schemas['Timeline'];
  wanted: Periods | null;
  onPeriods: (periods: Periods) => void;
}) {
  const { data, wanted, onPeriods } = props;
  const comparison = useRef<HTMLDivElement>(null);
  const [note, setNote] = useState<string | null>(null);
  const latest = useRef(onPeriods);
  latest.current = onPeriods;
  const chart = useMemo(
    () =>
      timelineChart((change) => {
        const around = aroundChange(data, change);
        setNote(
          around
            ? null
            : `There is no whole day before or after “${change.title}” that could be compared.`,
        );
        if (around) latest.current(around);
        // The panel with the change closes first and gives the focus back.
        setTimeout(() => {
          comparison.current?.scrollIntoView({ block: 'nearest' });
          comparison.current?.focus();
        });
      }),
    [data],
  );
  const usual = useMemo(() => mostImportant(data)?.periods ?? halves(data), [data]);
  const periods = wanted ?? usual;
  const shaded = useMemo(
    () =>
      periods &&
      !isEmpty(data) &&
      !periodProblem(data, periods, 'a') &&
      !periodProblem(data, periods, 'b')
        ? [
            { name: 'A', ...periods.a },
            { name: 'B', ...periods.b },
          ]
        : [],
    [data, periods],
  );
  return (
    <>
      {data.is_sample_data && <SampleDataNotice />}
      <Timeline chart={chart} data={data} periods={shaded} />
      {!isEmpty(data) && (
        <div ref={comparison} tabIndex={-1}>
          <Card title="Compare two periods">
            {note && <p>{note}</p>}
            <ComparePeriods
              data={data}
              periods={periods}
              onPeriods={(next) => {
                setNote(null);
                onPeriods(next);
              }}
            />
          </Card>
        </div>
      )}
    </>
  );
}

/** Without a change to look at, the two latest stretches of the same length. */
function halves(data: Schemas['Timeline']): Periods | null {
  const [first, last] = [time(data.since), time(data.whole_days_until)];
  const days = Math.min(28, Math.floor((last - first) / DAY / 2));
  if (days < 1) return null;
  const middle = last - days * DAY;
  return { a: { from: middle - days * DAY, to: middle }, b: { from: middle, to: last } };
}
