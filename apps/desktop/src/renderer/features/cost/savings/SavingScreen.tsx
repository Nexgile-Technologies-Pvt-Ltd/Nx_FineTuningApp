/** The net saving of one model line in one month. Each line of the statement opens its rows. */
import { unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDate,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { Entries } from '../Entries';
import { money } from '../text';
import {
  amountsOf,
  DEDUCTIONS,
  digitsFor,
  exact,
  type FailedRequest,
  type MadePart,
  minus,
  type Part,
  result,
  type Saving,
  type SavingDay,
  type SavingDetails,
  spanOf,
} from './words';

export function SavingScreen({ params }: ScreenProps) {
  const month = params.month ?? '';
  const lineId = params.line ?? '';
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/cost/savings/{month}/lines/{line_id}', {
          params: { path: { month, line_id: lineId } },
          signal,
        }),
      ),
    [month, lineId],
  );
  return (
    <Load state={found} loadingLabel="Working out the saving">
      {(data) => <OneLine data={data} />}
    </Load>
  );
}

function OneLine({ data }: { data: SavingDetails }) {
  const { saving, label, month } = data;
  // each click counts, so that opening the same line again also leads to its rows
  const [opened, setOpened] = useState<{ part: Part; nth: number } | null>(null);
  const open = (part: Part) => setOpened((old) => ({ part, nth: (old?.nth ?? 0) + 1 }));
  const digits = digitsFor(amountsOf(saving));
  return (
    <div className="nx-stack">
      <PageHeader
        title={`${saving.line.label}, ${label}`}
        trail={<Link to={`/cost?view=savings&month=${month}`}>Net savings</Link>}
      >
        What this model line saved in the month, after everything that it cost.
      </PageHeader>
      {!data.is_over && (
        <Notice tone="info" title={`${label} is not over.`}>
          The answers count up to now, and the cost of making the model with its part of the whole
          month.
        </Notice>
      )}
      {saving.net === null ? (
        <NoNumber saving={saving} />
      ) : (
        <>
          {saving.caveats.map((it) => (
            <Notice
              key={it.text}
              tone={it.real_saving === 'lower' ? 'warn' : 'info'}
              title={CAVEATS[it.real_saving]}
            >
              {it.text}
            </Notice>
          ))}
          <Card title={`${result(saving, digits)} after all costs`}>
            <Statement saving={saving} digits={digits} onOpen={open} />
          </Card>
          {opened && <Rows key={opened.nth} data={data} part={opened.part} />}
          <Baseline data={data} />
        </>
      )}
    </div>
  );
}

const CAVEATS: Record<Saving['caveats'][number]['real_saving'], string> = {
  lower: 'The real net saving is lower.',
  higher: 'The real net saving is higher.',
  the_same: 'Good to know',
};

function NoNumber({ saving }: { saving: Saving }) {
  const fit = new URLSearchParams({
    ...(saving.project && { project: saving.project.id }),
    line: saving.line.id,
    part: 'watch',
  });
  return (
    <EmptyState
      title="No saving is reported"
      {...(saving.state === 'no_baseline' &&
        saving.project && { action: <Link to={`/fit?${fit}`}>Open the baseline</Link> })}
    >
      {saving.reason} {saving.next_step}
    </EmptyState>
  );
}

interface Line {
  id: string;
  name: string;
  amount: Saving['net'];
  detail: string;
  part: Part;
  isSum?: boolean;
}

function linesOf(saving: Saving): Line[] {
  return [
    {
      id: 'old_cost',
      name: 'Cost before',
      amount: saving.old_cost,
      detail: `${formatNumber(saving.requests)} answers, at the prices of the baseline.`,
      part: 'answers',
    },
    {
      id: 'answers_cost',
      name: 'Cost of the answers',
      amount: minus(saving.answers_cost),
      detail: saving.answers_cost
        ? 'Requests, and GPU time in which the model server worked.'
        : 'Nobody knows it yet, so it is not in the net saving.',
      part: 'answers',
    },
    {
      id: 'gross',
      name: 'Gross saving',
      amount: saving.gross,
      detail: '',
      part: 'answers',
      isSum: true,
    },
    ...saving.deductions.map((it) => ({
      id: it.kind,
      name: DEDUCTIONS[it.kind],
      amount: minus(it.amount),
      detail: it.detail,
      part: it.kind,
    })),
    {
      id: 'net',
      name: 'Net saving',
      amount: saving.net,
      detail: '',
      part: 'answers',
      isSum: true,
    },
  ];
}

function Statement(props: { saving: Saving; digits: 2 | 6; onOpen: (part: Part) => void }) {
  const { saving, digits, onOpen } = props;
  const strong = (row: Line, text: string) => (row.isSum ? <strong>{text}</strong> : text);
  const columns: Array<Column<Line>> = [
    { id: 'name', header: 'Line', cell: (row) => strong(row, row.name), minWidth: 14, grow: 1 },
    {
      id: 'amount',
      header: 'Amount',
      cell: (row) => strong(row, exact(row.amount, digits)),
      align: 'end',
      minWidth: 9,
    },
    {
      id: 'detail',
      header: 'What it is',
      cell: (row) => row.detail,
      minWidth: 20,
      grow: 5,
    },
  ];
  return (
    <div className="nx-stack">
      <p className="nx-hint">Open a line to see the rows behind it.</p>
      <DataTable
        label="Statement"
        columns={columns}
        rows={linesOf(saving)}
        rowId={(row) => row.id}
        layout="fit"
        onOpenRow={(row) => onOpen(row.part)}
      />
    </div>
  );
}

function Baseline({ data }: { data: SavingDetails }) {
  const { baseline } = data;
  if (!baseline) return null;
  return (
    <Card title={`Compared with ${baseline.model}, baseline ${baseline.number}`}>
      <KeyValueList
        items={[
          { label: 'Bought as', value: baseline.path },
          { label: '1M input tokens', value: money(baseline.input_per_million) },
          {
            label: '1M input tokens from the cache',
            value: baseline.cached_input_per_million
              ? money(baseline.cached_input_per_million)
              : 'No lower price',
          },
          { label: '1M output tokens', value: money(baseline.output_per_million) },
          { label: 'Frozen', value: formatDateTime(baseline.frozen_at) },
          { label: 'Price read', value: formatDate(baseline.read_on) },
          { label: 'Source', value: baseline.source_url ?? 'No link' },
        ]}
      />
    </Card>
  );
}

// --- The rows behind a line of the statement --------------------------------------------------------

const TITLES: Record<Part, string> = {
  answers: 'The answers of each day',
  training: 'What training cost',
  examples: 'What making examples cost',
  evaluation: 'What evaluation cost',
  idle_gpus: 'GPU time that waited',
  failed_answers: 'Failed answers and repeats of each day',
  lost_cache: 'The prompt cache of each day',
};

const ACTIVITY = {
  training: 'training',
  examples: 'generation',
  evaluation: 'evaluation',
} as const;

function Rows({ data, part }: { data: SavingDetails; part: Part }) {
  const heading = useRef<HTMLHeadingElement>(null);
  // the rows appear below the statement, so bring them into view and tell a screen reader
  useEffect(() => {
    heading.current?.focus();
    heading.current?.scrollIntoView?.({ block: 'start' });
  }, []);
  return (
    <section className="nx-stack" aria-labelledby="saving-rows">
      <h2 id="saving-rows" ref={heading} tabIndex={-1}>
        {TITLES[part]}
      </h2>
      <PartRows data={data} part={part} />
    </section>
  );
}

function PartRows({ data, part }: { data: SavingDetails; part: Part }) {
  const line_id = data.saving.line.id;
  const span = spanOf(data.month);
  switch (part) {
    case 'training':
    case 'examples':
    case 'evaluation':
      return <Made data={data} kind={part} />;
    case 'idle_gpus':
      return <Entries query={{ line_id, activity: 'serving', idle: true, ...span }} />;
    case 'failed_answers':
      return (
        <>
          <Days data={data} columns={failedColumns} />
          <Failed data={data} />
        </>
      );
    case 'lost_cache':
      return <Days data={data} columns={cacheColumns} />;
    default:
      return (
        <>
          <Days data={data} columns={answerColumns} />
          <h3>Costs in the ledger</h3>
          <Entries query={{ line_id, activity: 'serving', ...span }} />
        </>
      );
  }
}

const day: Column<SavingDay> = {
  id: 'day',
  header: 'Day (UTC)',
  cell: (row) => formatDate(row.day),
  minWidth: 9,
  grow: 1,
};

function count(id: string, header: string, of: (row: SavingDay) => string | number | null) {
  return {
    id,
    header,
    cell: (row: SavingDay) => {
      const value = of(row);
      return value === null ? 'Not reported' : formatNumber(Number(value));
    },
    align: 'end' as const,
    minWidth: 9,
  };
}

function amount(id: string, header: string, of: (row: SavingDay) => Saving['net']) {
  return {
    id,
    header,
    cell: (row: SavingDay) => exact(of(row), digitsFor([of(row)])),
    align: 'end' as const,
    minWidth: 9,
  };
}

const answerColumns: Array<Column<SavingDay>> = [
  day,
  count('requests', 'Requests', (row) => row.requests),
  count('input', 'Input tokens', (row) => row.input_tokens),
  count('output', 'Output tokens', (row) => row.output_tokens),
  amount('old', 'Cost before', (row) => row.old_cost),
  amount('answers', 'Cost of the answers', (row) => row.answers_cost),
];

const failedColumns: Array<Column<SavingDay>> = [
  day,
  count('requests', 'Answers', (row) => row.requests),
  amount('failed', 'Failed answers and repeats', (row) => row.failed_answers),
];

const cacheColumns: Array<Column<SavingDay>> = [
  day,
  count('input', 'Input tokens', (row) => row.input_tokens),
  count('before', 'From the cache before', (row) => row.cached_before),
  count('now', 'From the cache now', (row) => row.cached_tokens),
  amount('lost', 'Lost', (row) => row.lost_cache),
];

function Days({ data, columns }: { data: SavingDetails; columns: Array<Column<SavingDay>> }) {
  return (
    <DataTable
      label="Days"
      columns={columns}
      rows={data.days}
      rowId={(row) => row.day}
      whenEmpty={
        <EmptyState title={`No answers in ${data.label}`}>
          A day is listed here when the tuned model answered a request, or its GPUs ran.
        </EmptyState>
      }
    />
  );
}

const madeColumns = (months: number): Array<Column<MadePart>> => [
  { id: 'paid', header: 'Paid in', cell: (row) => row.paid_in_label, minWidth: 10, grow: 1 },
  { id: 'total', header: 'Paid', cell: (row) => money(row.total), align: 'end', minWidth: 9 },
  {
    id: 'number',
    header: 'Month',
    cell: (row) => `${row.number} of ${months}`,
    align: 'end',
    minWidth: 7,
  },
  {
    id: 'part',
    header: 'Part of this month',
    cell: (row) => money(row.part),
    align: 'end',
    minWidth: 9,
  },
  {
    id: 'later',
    header: 'Left for later months',
    cell: (row) => money(row.later),
    align: 'end',
    minWidth: 9,
  },
];

function Made({ data, kind }: { data: SavingDetails; kind: keyof typeof ACTIVITY }) {
  const rows = data.made.filter((it) => it.kind === kind);
  const first = rows.map((it) => it.paid_in).sort()[0];
  if (!first) {
    return (
      <EmptyState title="Nothing was paid for this">
        Costs appear here by themselves when a job runs.
      </EmptyState>
    );
  }
  const { start } = spanOf(first);
  const { end } = spanOf(data.month);
  return (
    <>
      <DataTable
        label="Parts of this month"
        columns={madeColumns(data.spread_months)}
        rows={rows}
        rowId={(row) => row.paid_in}
      />
      <h3>Costs in the ledger</h3>
      <Entries query={{ line_id: data.saving.line.id, activity: ACTIVITY[kind], start, end }} />
    </>
  );
}

const failedRequestColumns: Array<Column<FailedRequest>> = [
  { id: 'at', header: 'When', cell: (row) => formatDateTime(row.at), minWidth: 13, grow: 1 },
  {
    id: 'result',
    header: 'What happened',
    cell: (row) => (row.result === 'interrupted' ? 'Broke off' : 'Failed'),
    minWidth: 9,
  },
  {
    id: 'error',
    header: 'Error',
    cell: (row) => row.error_code ?? 'None given',
    minWidth: 14,
    grow: 2,
  },
  {
    id: 'tokens',
    header: 'Tokens',
    cell: (row) =>
      row.input_tokens === null
        ? 'Not counted'
        : formatNumber(Number(row.input_tokens) + Number(row.output_tokens ?? 0)),
    align: 'end',
    minWidth: 8,
  },
];

function Failed({ data }: { data: SavingDetails }) {
  const path = { month: data.month, line_id: data.saving.line.id };
  const rows = useCursorRows<FailedRequest>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/cost/savings/{month}/lines/{line_id}/failed', {
          params: { path, query: { cursor, limit } },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [path.month, path.line_id],
  );
  return (
    <>
      <h3>Requests that failed or broke off</h3>
      <DataTable
        label="Requests that failed or broke off"
        columns={failedRequestColumns}
        rows={rows}
        rowId={(row) => row.id}
        whenEmpty={
          <EmptyState title="No single requests">
            None failed, or they are older than the log of the router keeps them.
          </EmptyState>
        }
      />
    </>
  );
}
