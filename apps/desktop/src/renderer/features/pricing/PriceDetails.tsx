/** One price with its source, what can be done with it, and a calculator. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Form,
  formatNumber,
  KeyValueList,
  Notice,
  NumberField,
  parseNumber,
  TextField,
  useForm,
  formatDate,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { exact, money, pathLabel, type Price, type PriceEntry, today } from './text';

interface Props {
  entry: PriceEntry;
  onChanged: () => void;
  onEdit: () => void;
}

export function PriceDetails({ entry, onChanged, onEdit }: Props) {
  const { price } = entry;
  const [withdrawing, setWithdrawing] = useState(false);
  return (
    <div className="nx-stack">
      {entry.withdrawn_at && (
        <Notice tone="quiet" title="This price is not in use any more.">
          Reason: {entry.withdrawn_because}
        </Notice>
      )}
      {entry.needs_check && (
        <Notice tone="warn" title="Check this price">
          Nobody compared it with its source for more than 90 days.
        </Notice>
      )}
      {price.kind === 'token' && (
        <DataTable
          label="Prices for 1M tokens"
          columns={rateColumns}
          rows={price.rates}
          rowId={(rate) => rate.over_input_tokens}
          layout="fit"
        />
      )}
      <KeyValueList items={facts(price)} />
      {!entry.withdrawn_at && !withdrawing && (
        <div className="nx-row">
          <ConfirmPrice price={price} onDone={onChanged} />
          <Button icon="edit" onClick={onEdit}>
            Enter a new price
          </Button>
          <Button icon="archive" onClick={() => setWithdrawing(true)}>
            Take out of use
          </Button>
        </div>
      )}
      {withdrawing && (
        <WithdrawPrice price={price} onDone={onChanged} onCancel={() => setWithdrawing(false)} />
      )}
      {price.kind === 'token' ? <BlendedPrice price={price} /> : <OwnGpuPrice price={price} />}
    </div>
  );
}

type Rate = Price['rates'][number];

/** The cache prices are optional, and an empty one counts at the full input price. */
const cache = (amount: Rate['cached_input']): string => (amount ? exact(amount) : 'As input');

const rateColumns: Array<Column<Rate>> = [
  {
    id: 'which',
    header: 'For 1M tokens',
    cell: (rate) =>
      rate.over_input_tokens === '0'
        ? 'Ordinary prompts'
        : `Prompts over ${formatNumber(Number(rate.over_input_tokens))} tokens`,
    minWidth: 12,
    grow: 2,
  },
  { id: 'input', header: 'Input', cell: (rate) => exact(rate.input), align: 'end', minWidth: 5 },
  { id: 'output', header: 'Output', cell: (rate) => exact(rate.output), align: 'end', minWidth: 5 },
  {
    id: 'cached',
    header: 'Cached input',
    cell: (rate) => cache(rate.cached_input),
    align: 'end',
    minWidth: 7,
  },
  {
    id: 'write',
    header: 'Cache write',
    cell: (rate) => cache(rate.cache_write),
    align: 'end',
    minWidth: 7,
  },
];

function facts(price: Price) {
  return [
    { label: 'Way of buying', value: pathLabel(price) },
    ...(price.hourly ? [{ label: 'One GPU for one hour', value: exact(price.hourly) }] : []),
    { label: 'Counts from', value: formatDate(price.starts_on) },
    { label: 'Read at its source on', value: formatDate(price.read_on) },
    {
      label: 'Source',
      value: price.source_url ? (
        <a href={price.source_url} target="_blank" rel="noreferrer">
          {price.source_url}
        </a>
      ) : (
        'No link. See the note.'
      ),
    },
    ...(price.source_note ? [{ label: 'Note', value: price.source_note }] : []),
    { label: 'Entered by', value: price.built_in ? 'Came with the app' : 'You or your team' },
  ];
}

function ConfirmPrice({ price, onDone }: { price: Price; onDone: () => void }) {
  const form = useForm({
    initial: {},
    onSubmit: async () => {
      await unwrap(
        engine.POST('/api/v1/pricing/prices/{price_id}/confirm', {
          params: { path: { price_id: price.id } },
          body: { read_on: today() },
        }),
      );
      onDone();
    },
  });
  return (
    <>
      <Button icon="check" busy={form.busy} onClick={() => void form.submit()}>
        I checked it today, it is right
      </Button>
      {form.problem && (
        <Notice tone="bad" title={form.problem.detail}>
          {form.problem.next_step}
        </Notice>
      )}
    </>
  );
}

function WithdrawPrice(props: { price: Price; onDone: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({ reason: reason.trim() ? null : 'Write down why.' }),
    onSubmit: async ({ reason }) => {
      await unwrap(
        engine.POST('/api/v1/pricing/prices/{price_id}/withdraw', {
          params: { path: { price_id: props.price.id } },
          body: { reason },
        }),
      );
      props.onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Take out of use" onCancel={props.onCancel}>
      <TextField
        label="Why must this price not count any more?"
        hint="The price stays in the book with this reason. Costs that used it stay as they are."
        maxLength={1000}
        {...form.field('reason')}
      />
    </Form>
  );
}

/** FIT-4: input share × input price + output share × output price. */
function BlendedPrice({ price }: { price: Price }) {
  const [result, setResult] = useState<{ amount: string; used: string[] } | null>(null);
  const form = useForm({
    initial: { input: '80', output: '20', cached: '0', prompt: '' },
    validate: (values) => ({
      input: share(values.input),
      output: share(values.output),
      cached: share(values.cached),
      prompt: values.prompt && !whole(values.prompt) ? 'Enter a whole number of tokens.' : null,
    }),
    onSubmit: async (values) => {
      setResult(null);
      const answer = await unwrap(
        engine.GET('/api/v1/pricing/blended', {
          params: {
            query: {
              model: price.item,
              path: price.path,
              on: price.starts_on,
              input_share: asShare(values.input),
              output_share: asShare(values.output),
              cached_share_of_input: asShare(values.cached),
              typical_input_tokens: whole(values.prompt),
            },
          },
        }),
      );
      setResult({
        amount: answer.per_million ? exact(answer.per_million) : answer.reason,
        used: answer.used,
      });
    },
  });
  return (
    <Card title="Blended price for 1M tokens">
      <Form form={form} submitLabel="Calculate">
        <div className="nx-row">
          <NumberField label="Input share" unit="%" {...form.field('input')} />
          <NumberField label="Output share" unit="%" {...form.field('output')} />
          <NumberField label="Cached part of the input" unit="%" {...form.field('cached')} />
          <NumberField
            label="Length of a prompt"
            unit="tokens"
            optional
            {...form.field('prompt')}
          />
        </div>
      </Form>
      <div role="status">
        {result && (
          <>
            <p>
              <strong>{result.amount}</strong>
            </p>
            {result.used.map((sentence) => (
              <p key={sentence}>{sentence}</p>
            ))}
          </>
        )}
      </div>
    </Card>
  );
}

/** Own GPUs have an hourly price. The price for 1M tokens is always worked out, never typed. */
function OwnGpuPrice({ price }: { price: Price }) {
  const [result, setResult] = useState<string[] | null>(null);
  const form = useForm({
    initial: { count: '1', hours: '730', tokens: '1000000000' },
    validate: (values) => ({
      count: whole(values.count) ? null : 'Enter 1 or more.',
      hours: (parseNumber(values.hours) ?? 0) > 0 ? null : 'Enter a number above 0.',
      tokens: whole(values.tokens) ? null : 'Enter a whole number above 0.',
    }),
    onSubmit: async (values) => {
      setResult(null);
      const answer = await unwrap(
        engine.GET('/api/v1/pricing/own-gpu', {
          params: {
            query: {
              gpu: price.item,
              path: price.path,
              on: price.starts_on,
              gpu_count: whole(values.count) ?? 1,
              hours: String(parseNumber(values.hours)),
              tokens: whole(values.tokens) ?? 1,
            },
          },
        }),
      );
      setResult(
        answer.per_million
          ? [
              `${exact(answer.per_million)} for 1M tokens`,
              `${money(answer.total)} in all.`,
              answer.assumptions,
            ]
          : [answer.reason, answer.next_step],
      );
    },
  });
  return (
    <Card title="What 1M tokens cost on this GPU">
      <Form form={form} submitLabel="Calculate">
        <div className="nx-row">
          <NumberField label="GPUs" {...form.field('count')} />
          <NumberField
            label="Hours you pay for"
            hint="A month has about 730."
            {...form.field('hours')}
          />
          <NumberField label="Tokens in that time" {...form.field('tokens')} />
        </div>
      </Form>
      <div role="status">
        {result?.map((sentence, index) =>
          index === 0 ? (
            <p key={sentence}>
              <strong>{sentence}</strong>
            </p>
          ) : (
            <p key={sentence}>{sentence}</p>
          ),
        )}
      </div>
    </Card>
  );
}

function share(text: string): string | null {
  const value = parseNumber(text);
  return value !== null && value >= 0 && value <= 100 ? null : 'Enter 0 to 100.';
}

/** "80" becomes "0.8". The engine calculates with this text, so the point is moved, not divided. */
export function asShare(percent: string): string {
  const [whole = '0', part = ''] = percent
    .trim()
    .replace(/[\s,+]/g, '')
    .split('.');
  const digits = whole.padStart(3, '0');
  return `${digits.slice(0, -2)}.${digits.slice(-2)}${part}`;
}

function whole(text: string): number | null {
  const value = parseNumber(text);
  return value !== null && Number.isSafeInteger(value) && value > 0 ? value : null;
}
