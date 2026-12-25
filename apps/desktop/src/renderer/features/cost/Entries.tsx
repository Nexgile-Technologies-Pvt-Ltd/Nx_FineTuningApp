/** Single costs. Each one opens its job or request, and the price that it used. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  Form,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  SidePanel,
  StatusLabel,
  TextField,
  useCursorRows,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { allFeatures } from '../../app/features';
import type { CostQuery } from './CostScreen';
import { ACTIVITIES, type Entry, money } from './text';

const BASIS = {
  measured: <StatusLabel tone="good">Measured</StatusLabel>,
  calculated: <StatusLabel tone="info">Calculated from a price</StatusLabel>,
  estimated: <StatusLabel tone="warn">Estimated</StatusLabel>,
} satisfies Record<Entry['basis'], ReactNode>;

const columns: Array<Column<Entry>> = [
  { id: 'at', header: 'When', cell: (row) => formatDateTime(row.occurred_at), minWidth: 13 },
  { id: 'activity', header: 'Kind of work', cell: (row) => ACTIVITIES[row.activity], minWidth: 10 },
  {
    id: 'item',
    header: 'Model or GPU',
    cell: (row) => row.item ?? 'Not named',
    minWidth: 12,
    grow: 2,
  },
  {
    id: 'owner',
    header: 'For',
    cell: (row) => row.line?.label ?? row.project?.label ?? 'Not assigned',
    minWidth: 12,
    grow: 2,
  },
  {
    id: 'basis',
    header: 'How sure',
    cell: (row) =>
      row.corrects ? <StatusLabel tone="quiet">Correction</StatusLabel> : BASIS[row.basis],
    minWidth: 13,
  },
  {
    id: 'amount',
    header: 'Cost',
    cell: (row) => (row.amount ? money(row.amount) : 'No price yet'),
    align: 'end',
    minWidth: 8,
  },
];

export function Entries({ query }: { query: CostQuery }) {
  const [open, setOpen] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const rows = useCursorRows<Entry>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/cost/entries', {
          params: { query: { ...query, cursor, limit } },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [JSON.stringify(query), version],
  );
  return (
    <>
      <DataTable
        label="Single costs"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={(row) => setOpen(row.corrects ?? row.id)}
        whenEmpty={
          <EmptyState title="No costs match">Choose a longer period, or clear a filter.</EmptyState>
        }
      />
      <SidePanel open={open !== null} title="Cost" onClose={() => setOpen(null)}>
        {open && <Details id={open} onChanged={() => setVersion((old) => old + 1)} />}
      </SidePanel>
    </>
  );
}

function Details({ id, onChanged }: { id: string; onChanged: () => void }) {
  const [correcting, setCorrecting] = useState(false);
  const details = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/cost/entries/{entry_id}', {
          params: { path: { entry_id: id } },
          signal,
        }),
      ),
    [id],
  );
  return (
    <Load state={details} loadingLabel="Loading this cost">
      {({ entry, corrections, amount_now, exact_now }) => (
        <div className="nx-stack">
          {!amount_now && (
            <Notice tone="warn" title="This cost has no price yet.">
              It is not in any sum. Add the price in the price book, or enter the amount here.
            </Notice>
          )}
          <KeyValueList
            items={[
              { label: 'Cost', value: exact_now ?? 'No price yet' },
              ...(corrections.length > 0
                ? [{ label: 'First recorded as', value: entry.exact_amount ?? 'No price yet' }]
                : []),
              ...facts(entry),
            ]}
          />
          {entry.notes.map((note) => (
            <p key={note}>{note}</p>
          ))}
          {entry.note && <p dir="auto">{entry.note}</p>}
          {corrections.length > 0 && (
            <section aria-label="Corrections">
              <h3>Corrections</h3>
              <ul>
                {corrections.map((added) => (
                  <li key={added.id}>
                    {formatDateTime(added.recorded_at)}: {money(added.amount)}. {added.notes[0]}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {correcting ? (
            <Correct
              entry={entry}
              onCancel={() => setCorrecting(false)}
              onSaved={() => {
                setCorrecting(false);
                onChanged();
                if (details.status !== 'loading') details.reload();
              }}
            />
          ) : (
            <div className="nx-row">
              <Button icon="edit" onClick={() => setCorrecting(true)}>
                Correct the amount
              </Button>
            </div>
          )}
        </div>
      )}
    </Load>
  );
}

function facts(entry: Entry) {
  const tokens = (count: string | null, label: string) =>
    count === null ? [] : [{ label, value: formatNumber(Number(count)) }];
  return [
    { label: 'How sure', value: BASIS[entry.basis] },
    { label: 'When', value: formatDateTime(entry.occurred_at) },
    {
      label: entry.source_kind === 'job' ? 'Job' : 'Request',
      value: <Source kind={entry.source_kind} id={entry.source_id} />,
    },
    {
      label: 'Price used',
      value: entry.price_id ? (
        <Link to={`/pricing?price=${encodeURIComponent(entry.price_id)}`}>Open the price</Link>
      ) : (
        'None'
      ),
    },
    { label: 'Model or GPU', value: entry.item ?? 'Not named' },
    { label: 'Kind of work', value: ACTIVITIES[entry.activity] },
    { label: 'Project', value: entry.project?.label ?? 'Not assigned' },
    { label: 'Model line', value: entry.line?.label ?? 'Not assigned' },
    { label: 'Agent', value: entry.agent_id ?? 'Not assigned' },
    { label: 'Business unit', value: entry.business_unit ?? 'Not assigned' },
    { label: 'Cost centre', value: entry.cost_centre ?? 'Not assigned' },
    ...tokens(entry.input_tokens, 'Input tokens'),
    ...tokens(entry.cached_input_tokens, 'Of these, from the cache'),
    ...tokens(entry.cache_write_tokens, 'Of these, written to the cache'),
    ...tokens(entry.output_tokens, 'Output tokens'),
    ...(entry.gpu_seconds === null
      ? []
      : [{ label: 'GPU hours', value: formatNumber(Number(entry.gpu_seconds) / 3600) }]),
  ];
}

const SOURCE_SCREENS = { job: '/jobs', request: '/traces' } as const;

/** A link when the app has a screen for jobs or requests. Until then, the ID to look for. */
function Source({ kind, id }: { kind: Entry['source_kind']; id: string }) {
  const start = SOURCE_SCREENS[kind];
  const paths = allFeatures.flatMap((feature) => feature.routes.map((route) => route.path));
  if (!paths.some((path) => path.startsWith(`${start}/:`))) return <code>{id}</code>;
  return <Link to={`${start}/${encodeURIComponent(id)}`}>{id}</Link>;
}

function Correct(props: { entry: Entry; onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { amount: '', currency: props.entry.amount?.currency ?? 'USD', reason: '' },
    validate: (values) => ({
      amount: values.amount.trim() ? null : 'Enter the right amount. Enter 0 when it was free.',
      currency: /^[A-Z]{3}$/.test(values.currency.trim())
        ? null
        : 'Use three letters, such as USD.',
      reason: values.reason.trim() ? null : 'Write down why.',
    }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/cost/entries/{entry_id}/corrections', {
          params: { path: { entry_id: props.entry.id } },
          body: {
            amount: values.amount.trim(),
            currency: values.currency.trim(),
            reason: values.reason,
          },
        }),
      );
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save the right amount" onCancel={props.onCancel}>
      <NumberField
        label="Right amount"
        hint="The whole amount, not the difference. The first entry stays as it is."
        {...form.field('amount')}
      />
      <TextField label="Currency" maxLength={3} {...form.field('currency')} />
      <TextField
        label="Reason"
        hint="For example “the bill of December says so”."
        maxLength={1000}
        {...form.field('reason')}
      />
    </Form>
  );
}
