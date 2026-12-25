/** The break-even volume against every model that passes the test (FIT-11). */
import type { Schemas } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  formatDate,
  formatNumber,
  KeyValueList,
  StatusLabel,
  type Tone,
} from '@nexgile/ui';
import { Chart, defineChart, type Reference } from '@nexgile/ui/charts';
import { money } from '../estimate/ResultView';

export type Rivals = Schemas['FitRivals'];
type Rival = Schemas['FitRival'];

const BILLION = 1_000_000_000;
/** 26097500000 as "26.1B", and small volumes with more digits, never as 0. */
const billions = (tokens: number): string =>
  `${formatNumber(
    tokens / BILLION,
    tokens === 0 || tokens >= BILLION / 10
      ? { maximumFractionDigits: 1 }
      : { maximumSignificantDigits: 2 },
  )}B`;

const TONES: Record<Rivals['outcome'], Tone> = {
  pays: 'good',
  below: 'bad',
  never: 'bad',
  volume_unknown: 'info',
  nothing_to_compare: 'info',
  gpu_price_unknown: 'info',
};

/** Models that own GPUs beat from some volume on. The others have no bar, because it would never end. */
const withBar = (data: Rivals) => data.rivals.filter((it) => it.break_even.tokens !== null);
const nameOf = (it: Rival) => `${it.name}, ${money(it.price.amount)} for 1M`;

function volumes({ current_volume, planned_volume }: Rivals): Reference[] {
  const now = current_volume === null ? null : Number(current_volume);
  const planned = planned_volume === null ? null : Number(planned_volume);
  const line = (at: number, name: string): Reference => ({
    axis: 'y',
    at,
    label: `${name}, ${billions(at)}`,
  });
  if (now !== null && now === planned) return [line(now, 'Now and planned')];
  return [
    ...(now === null ? [] : [line(now, 'Now')]),
    ...(planned === null ? [] : [line(planned, 'Planned')]),
  ];
}

export const breakEvenChart = defineChart<Rivals>({
  id: 'break-even-volume',
  question: 'From how many tokens a month do own GPUs cost no more than each model that passes?',
  headline: (data) => ({
    finding: data.headline,
    action: data.action,
    tone: TONES[data.outcome],
  }),
  source: (data) => {
    const days = data.rivals.flatMap((it) => it.price.read_on ?? []).sort();
    const newest = days.at(-1);
    return {
      name: `Test of ${data.test_set ?? 'no test set'}, and prices${newest ? ` read on ${formatDate(newest)}` : ''}`,
      datasetVersion: null,
      timeRange: null,
      sampleSize: data.cases,
      unit: ['test case', 'test cases'],
    };
  },
  plot: (data) => {
    const bars = withBar(data);
    const lines = volumes(data);
    const highest = Math.max(
      ...bars.map((it) => Number(it.break_even.tokens)),
      ...lines.map((it) => Number(it.at)),
    );
    const planned = data.planned_volume === null ? null : Number(data.planned_volume);
    return {
      kind: 'bar',
      horizontal: true,
      x: { label: 'Model that passes, price of 1M tokens', kind: 'category' },
      y: {
        label: 'Tokens a month',
        kind: 'number',
        format: billions,
        domain: [0, highest],
        scale: 'linear',
      },
      series: [
        {
          id: 'volume',
          name: 'Own GPUs cost no more from',
          marks: bars.map((it) => {
            const tokens = Number(it.break_even.tokens);
            const reached = planned !== null && planned >= tokens;
            const gpus = it.break_even.gpus ?? data.gpus;
            return {
              id: it.model_id,
              x: nameOf(it),
              y: tokens,
              ...(it.more_gpus && { label: `${billions(tokens)}, ${formatNumber(gpus)} GPUs` }),
              ...(reached && { tone: 'good' as const }),
              note: [
                ...(it.more_gpus ? [`needs ${formatNumber(gpus)} GPUs`] : []),
                ...(planned === null ? [] : [reached ? 'the plan reaches it' : 'above the plan']),
              ].join(', '),
            };
          }),
        },
      ],
      ...(lines.length > 0 && { references: lines }),
    };
  },
  behind: ({ index }, data) => {
    const it = withBar(data)[index];
    return (
      it && (
        <KeyValueList
          items={[
            { label: 'Own GPUs cost no more from', value: it.break_even.text },
            { label: 'Result of the test', value: it.tested },
            {
              label: 'Price of 1M tokens',
              value: (
                <>
                  {money(it.price.amount)}. {it.price.text}.{' '}
                  {it.price.source_url && it.price.read_on && (
                    <a href={it.price.source_url} target="_blank" rel="noreferrer">
                      Source, read on {formatDate(it.price.read_on)}
                    </a>
                  )}
                </>
              ),
            },
            ...(it.price.notes ?? []).map((note) => ({ label: 'Rate', value: note })),
          ]}
        />
      )
    );
  },
});

interface Row {
  name: string;
  tone: Tone;
  state: string;
  reason: string;
}

const COLUMNS: ReadonlyArray<Column<Row>> = [
  { id: 'name', header: 'Model', cell: (it) => it.name },
  {
    id: 'state',
    header: 'Test',
    cell: (it) => <StatusLabel tone={it.tone}>{it.state}</StatusLabel>,
  },
  { id: 'reason', header: 'Why it has no bar', grow: 3, cell: (it) => it.reason },
];

function rowsOf(data: Rivals): Row[] {
  return [
    ...data.rivals
      .filter((it) => it.break_even.tokens === null)
      .map((it) => ({
        name: nameOf(it),
        tone: 'good' as const,
        state: 'Passes',
        reason: it.break_even.text,
      })),
    ...data.left_out.map((it) => ({
      name: it.name,
      tone: it.passes ? ('good' as const) : ('bad' as const),
      state: it.passes ? 'Passes' : 'Does not count',
      reason: it.reason,
    })),
  ];
}

export function BreakEven({ rivals }: { rivals: Rivals }) {
  // the estimate above asks for the price of a GPU already
  if (rivals.outcome === 'gpu_price_unknown') return null;
  const rows = rowsOf(rivals);
  return (
    <>
      {withBar(rivals).length > 0 ? (
        <Chart chart={breakEvenChart} data={rivals} />
      ) : (
        <Card title={rivals.headline}>{rivals.action && <p>{rivals.action}</p>}</Card>
      )}
      {rows.length > 0 && (
        <DataTable
          label="Models without a bar"
          layout="fit"
          columns={COLUMNS}
          rows={rows}
          rowId={(it) => it.name}
        />
      )}
      {withBar(rivals).length > 0 && (
        <ul>
          {rivals.notes.map((it) => (
            <li key={it}>{it}</li>
          ))}
        </ul>
      )}
    </>
  );
}
