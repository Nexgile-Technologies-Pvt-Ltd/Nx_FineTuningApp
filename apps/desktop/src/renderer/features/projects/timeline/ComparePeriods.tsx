/** Two periods of a model line side by side, first of all the days before and after a change. */
import {
  type Column,
  DataTable,
  formatDate,
  formatShare,
  NO_VALUE,
  type Option,
  plural,
  SelectField,
  StatusLabel,
  TextField,
  type Tone,
} from '@nexgile/ui';
import { type Span, spanWords } from '@nexgile/ui/charts';
import { type ReactNode, useMemo, useState } from 'react';
import { Link } from 'react-router';
import { digitsFor, moneyIn } from '../home-words';
import { points } from './chart';
import {
  alsoChanged,
  aroundChange,
  compareQuality,
  DAY,
  driftIn,
  type LineChange,
  type Periods,
  type QualityComparison,
  type Saved,
  savedIn,
  shareIn,
  time,
  type Timeline,
} from './compare';

/** "2026-11-06" for a moment, and back. */
export const isoDay = (at: number): string => new Date(at).toISOString().slice(0, 10);
export const dayStart = (day: string): number | null => {
  const at = Date.parse(`${day}T00:00:00Z`);
  return /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(at) ? at : null;
};

const signed = (value: number, words: string): string =>
  `${value > 0 ? '+' : value < 0 ? '−' : ''}${words.replace(/^[-−]/, '')}`;

const signedPoints = (value: number): string =>
  Math.abs(value) < 0.005 ? '0 points' : signed(value, points(Math.abs(value)));

interface Row {
  id: string;
  measure: string;
  a: ReactNode;
  b: ReactNode;
  difference: ReactNode;
}

const VERDICTS: Record<QualityComparison['verdict'], { tone: Tone; label: string }> = {
  lower: { tone: 'bad', label: 'B is worse' },
  higher: { tone: 'good', label: 'B is better' },
  unclear: { tone: 'info', label: 'No clear difference' },
  other_judge: { tone: 'warn', label: 'Cannot be compared' },
  missing: { tone: 'quiet', label: 'Not enough answers' },
};

function qualityRow({ a, b, verdict, difference }: QualityComparison): Row {
  const cell = (one: typeof a) =>
    one
      ? `${formatShare(one.passed / one.total)} of ${plural(one.total, 'scored answer', 'scored answers')}`
      : NO_VALUE;
  const { tone, label } = VERDICTS[verdict];
  let more: string | null = null;
  if (difference && a && b) {
    const value = b.passed / b.total - a.passed / a.total;
    const [low, high] = [signedPoints(difference.low), signedPoints(difference.high)];
    more = `${signedPoints(value)}. Likely between ${low} and ${high}.`;
  } else if (verdict === 'other_judge') {
    more = 'The answers were judged in another way in between.';
  } else {
    more = 'A point holds 7 days or more, and all of them have to lie in the period.';
  }
  return {
    id: 'quality',
    measure: 'As good as the reference',
    a: cell(a),
    b: cell(b),
    difference: (
      <>
        <StatusLabel tone={tone}>{label}</StatusLabel>
        <p>{more}</p>
      </>
    ),
  };
}

function rowsOf(data: Timeline, { a, b }: Periods): Row[] {
  const drift = [driftIn(data, a), driftIn(data, b)] as const;
  const share = [shareIn(data, a), shareIn(data, b)] as const;
  const [before, after] = share.map(({ line, all }) => (all > 0 ? line / all : null));
  const saved = [savedIn(data, a), savedIn(data, b)] as const;
  const digits = digitsFor(Math.max(...saved.map((one) => Math.abs(one?.perDay ?? 0))));
  const amount = (value: number, currency: string) =>
    moneyIn(digits, { currency, amount_micros: String(Math.round(value)) });
  const savedCell = (one: Saved | null) =>
    one
      ? `${amount(one.perDay, one.currency)} a day, over ${plural(one.days, 'day', 'days')}`
      : NO_VALUE;
  const shareCell = (value: number | null | undefined, all: number) =>
    typeof value === 'number'
      ? `${formatShare(value)} of ${plural(all, 'request', 'requests')}`
      : NO_VALUE;
  const [sa, sb] = saved;
  return [
    qualityRow(compareQuality(data, a, b)),
    {
      id: 'drift',
      measure: 'Largest clear change of the questions',
      a: drift[0] === null ? NO_VALUE : points(drift[0]),
      b: drift[1] === null ? NO_VALUE : points(drift[1]),
      difference:
        drift[0] === null || drift[1] === null ? NO_VALUE : signedPoints(drift[1] - drift[0]),
    },
    {
      id: 'traffic',
      measure: 'Share of the project’s requests',
      a: shareCell(before, share[0].all),
      b: shareCell(after, share[1].all),
      difference:
        typeof before === 'number' && typeof after === 'number'
          ? signedPoints(after - before)
          : NO_VALUE,
    },
    {
      id: 'savings',
      measure: 'Net savings',
      a: savedCell(sa),
      b: savedCell(sb),
      difference:
        sa && sb && sa.currency === sb.currency
          ? `${signed(sb.perDay - sa.perDay, amount(sb.perDay - sa.perDay, sa.currency))} a day`
          : NO_VALUE,
    },
  ];
}

/** Why these periods cannot be compared, at the field that has to change. */
export function periodProblem(data: Timeline, periods: Periods, name: 'a' | 'b'): string | null {
  const { from, to } = periods[name];
  if (to <= from) return 'The last day lies before the first day.';
  const [first, last] = [time(data.since), time(data.whole_days_until)];
  if (from < first || to > last) {
    return `Choose days from ${formatDate(isoDay(first))} to ${formatDate(isoDay(last - DAY))}.`;
  }
  const { a, b } = periods;
  if (name === 'b' && a.from < b.to && b.from < a.to) {
    return 'Period A has some of these days too. A day can only be in one of them.';
  }
  return null;
}

export interface ComparePeriodsProps {
  data: Timeline;
  periods: Periods | null;
  onPeriods: (periods: Periods) => void;
}

export function ComparePeriods({ data, periods, onPeriods }: ComparePeriodsProps) {
  const choices = useMemo(
    () =>
      data.changes.toReversed().flatMap((change) => {
        const around = aroundChange(data, change);
        return around ? [{ change, around }] : [];
      }),
    [data],
  );
  const same = (one: Periods) =>
    periods !== null &&
    one.a.from === periods.a.from &&
    one.a.to === periods.a.to &&
    one.b.from === periods.b.from &&
    one.b.to === periods.b.to;
  const chosen = choices.find((one) => same(one.around))?.change.id ?? '';
  if (!periods) {
    return <p>There are not enough days yet to compare two periods.</p>;
  }
  const problems = {
    a: periodProblem(data, periods, 'a'),
    b: periodProblem(data, periods, 'b'),
  };
  const good = !problems.a && !problems.b;
  const options: Option[] = choices.map(({ change }) => ({
    value: change.id,
    label: `${formatDate(change.at.slice(0, 10))}: ${change.title}`,
  }));
  return (
    <div className="nx-stack">
      <div className="projects-periods">
        {options.length > 0 && (
          <SelectField
            label="Before and after a change"
            value={chosen}
            placeholder="Days of your own"
            options={options}
            onChange={(id) => {
              const choice = choices.find((one) => one.change.id === id);
              if (choice) onPeriods(choice.around);
            }}
          />
        )}
        {(['a', 'b'] as const).map((name) => (
          <PeriodFields
            key={name}
            name={name}
            period={periods[name]}
            problem={problems[name]}
            onPeriod={(period) => onPeriods({ ...periods, [name]: period })}
          />
        ))}
      </div>
      {good && <Result data={data} periods={periods} />}
    </div>
  );
}

function PeriodFields(props: {
  name: 'a' | 'b';
  period: Span;
  problem: string | null;
  onPeriod: (period: Span) => void;
}) {
  const { name, period, problem, onPeriod } = props;
  const title = `Period ${name.toUpperCase()}`;
  return (
    <fieldset className="projects-period">
      <legend>{title}</legend>
      <DayField
        label="First day"
        at={period.from}
        error={problem}
        onDay={(from) => onPeriod({ ...period, from })}
      />
      <DayField
        label="Last day"
        at={period.to - DAY}
        onDay={(last) => onPeriod({ ...period, to: last + DAY })}
      />
    </fieldset>
  );
}

/** Keeps what is typed, because a day that is only half typed is not a day yet. */
function DayField(props: {
  label: string;
  at: number;
  error?: string | null;
  onDay: (at: number) => void;
}) {
  const { label, at, error, onDay } = props;
  const [typed, setTyped] = useState({ at, text: isoDay(at) });
  if (typed.at !== at) setTyped({ at, text: isoDay(at) });
  return (
    <TextField
      type="date"
      label={label}
      value={typed.text}
      error={typed.text === '' ? 'Choose a day.' : error}
      onChange={(text) => {
        const day = dayStart(text);
        setTyped({ at: day ?? at, text });
        if (day !== null) onDay(day);
      }}
    />
  );
}

const COLUMNS: ReadonlyArray<Column<Row>> = [
  { id: 'measure', header: 'Measure', cell: (row) => row.measure, minWidth: 12 },
  { id: 'a', header: 'Period A', cell: (row) => row.a, minWidth: 12 },
  { id: 'b', header: 'Period B', cell: (row) => row.b, minWidth: 12 },
  { id: 'difference', header: 'B against A', cell: (row) => row.difference, minWidth: 14 },
];

function Result({ data, periods }: { data: Timeline; periods: Periods }) {
  const rows = useMemo(() => rowsOf(data, periods), [data, periods]);
  const others = alsoChanged(data, periods);
  return (
    <>
      <p>
        A is {spanWords(periods.a)}. B is {spanWords(periods.b)}.
      </p>
      <DataTable
        label="Period B against period A"
        layout="fit"
        columns={COLUMNS}
        rows={rows}
        rowId={(row) => row.id}
      />
      {others.length > 0 && (
        <div>
          <p>
            {others.length === 1
              ? 'This changed in or between these days:'
              : `These ${others.length} things changed in or between these days, so a difference can have more than one cause:`}
          </p>
          <ul className="projects-changed">
            {others.map((one: LineChange) => (
              <li key={one.id}>
                {formatDate(one.at.slice(0, 10))}: <Link to={one.screen_path}>{one.title}</Link>
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}
