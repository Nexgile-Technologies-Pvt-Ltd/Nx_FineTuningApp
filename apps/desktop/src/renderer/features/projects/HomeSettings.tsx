/** The two choices behind the savings: the baseline, and the rates between currencies. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  Form,
  type FormErrors,
  formatDate,
  Notice,
  SearchField,
  TextField,
  toProblem,
  useCursorRows,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import type { Schemas } from '@nexgile/api-client';
import { engine } from '../../app/engine';
import { useFirstOpenPath } from '../../app/open-paths';
import { type HomeSettings, type HomeValue, rate } from './home-words';

type PriceEntry = Schemas['PriceEntryView'];

export async function saveSettings(settings: HomeSettings): Promise<void> {
  await unwrap(engine.PUT('/api/v1/projects/home/settings', { body: settings }));
}

const columns: ReadonlyArray<Column<PriceEntry>> = [
  {
    id: 'model',
    header: 'Model',
    cell: ({ price }) => <bdi>{price.item}</bdi>,
    minWidth: 13,
    grow: 3,
  },
  {
    id: 'path',
    header: 'Way of buying',
    cell: ({ price }) => [price.provider, price.region].filter(Boolean).join(', '),
    minWidth: 10,
    grow: 2,
  },
  {
    id: 'input',
    header: '1M input',
    cell: ({ price }) => rate(price.rates[0]?.input ?? null),
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'output',
    header: '1M output',
    cell: ({ price }) => rate(price.rates[0]?.output ?? null),
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'from',
    header: 'Price from',
    cell: ({ price }) => formatDate(price.starts_on),
    minWidth: 8,
  },
];

/** The price that counts today for each model and way of buying. */
export function newestOnly(entries: readonly PriceEntry[], today: string): PriceEntry[] {
  const found = new Map<string, PriceEntry>();
  for (const entry of entries) {
    const { price } = entry;
    if (price.kind !== 'token' || price.starts_on > today) continue;
    const key = `${price.path} ${price.item}`;
    const known = found.get(key);
    if (!known || known.price.starts_on < price.starts_on) found.set(key, entry);
  }
  return [...found.values()];
}

/** Every model with a price can be the baseline. The engine still uses the price of each day. */
export function BaselinePicker(props: {
  settings: HomeSettings;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { settings, onSaved, onCancel } = props;
  const book = useFirstOpenPath()('/pricing');
  const [text, setText] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  const rows = useCursorRows<PriceEntry>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/pricing/prices', {
          params: { query: { limit, text: text.trim(), ...(cursor ? { cursor } : {}) } },
          signal,
        }),
      );
      return {
        items: newestOnly(page.items, new Date().toISOString().slice(0, 10)),
        nextCursor: page.next_cursor ?? null,
      };
    },
    [text],
  );

  async function choose(baseline: HomeSettings['baseline']) {
    setProblem(null);
    try {
      await saveSettings({ ...settings, baseline });
      onSaved();
    } catch (error) {
      const refused = toProblem(error);
      setProblem(`${refused.detail} ${refused.next_step}`);
    }
  }

  return (
    <div className="nx-stack">
      <p>
        Choose the model that would answer if you did not have your own. The savings compare each
        request with the price of this model at that time.
      </p>
      {problem && (
        <Notice tone="bad" title="The baseline was not saved">
          {problem}
        </Notice>
      )}
      <SearchField
        label="Search the price book"
        placeholder="Search the price book"
        value={text}
        onChange={setText}
      />
      <DataTable
        label="Models with a price"
        columns={columns}
        rows={rows}
        rowId={({ price }) => price.id}
        onOpenRow={({ price }) => void choose({ model: price.item, path: price.path })}
        maxHeight="22rem"
        whenEmpty={
          <EmptyState title="No model with a price fits">
            {book ? <Link to={book}>Open the price book</Link> : 'Open the price book'} to add one.
          </EmptyState>
        }
      />
      <div className="nx-form-buttons">
        {settings.baseline && (
          <Button onClick={() => void choose(null)}>Compare with nothing</Button>
        )}
        <Button onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  );
}

type RateValues = Record<string, string>;

/** Every currency that has a cost or a price in this period, or a rate already. */
export function currenciesOf(value: HomeValue): string[] {
  const found = new Set([
    ...value.total.paid.map((amount) => amount.currency),
    ...value.prices.flatMap((price) => (price.input ? [price.input.currency] : [])),
    ...(value.settings.rates ?? []).map((one) => one.currency),
    ...(value.settings.currency ? [value.settings.currency] : []),
  ]);
  return [...found].sort();
}

function checkRates(values: RateValues): FormErrors<RateValues> {
  const errors: FormErrors<RateValues> = {};
  const target = (values.currency ?? '').trim();
  if (target && !/^[A-Z]{3}$/.test(target)) {
    errors.currency = 'Use three capital letters, such as USD.';
  }
  for (const [name, text] of Object.entries(values)) {
    const [part, currency] = name.split(' ');
    if (part !== 'rate' || currency === target || !text.trim()) continue;
    if (!/^\d+(\.\d+)?$/.test(text.trim()) || Number(text) <= 0) {
      errors[name] = 'Write it with a point, such as 1.08.';
    }
    if (!values[`day ${currency}`]) errors[`day ${currency}`] = 'Enter the day of this rate.';
    if (!target) errors.currency = 'Enter the currency that the rates lead to.';
  }
  return errors;
}

/** The app never looks up a rate. Somebody reads it, and says when. */
export function RatesForm(props: { value: HomeValue; onSaved: () => void; onCancel: () => void }) {
  const { value, onSaved, onCancel } = props;
  const { settings } = value;
  const known = currenciesOf(value);
  const form = useForm<RateValues>({
    initial: {
      currency: settings.currency ?? '',
      ...Object.fromEntries(
        known.flatMap((currency) => {
          const said = settings.rates?.find((one) => one.currency === currency);
          return [
            [`rate ${currency}`, said?.rate ?? ''],
            [`day ${currency}`, said?.read_on ?? ''],
          ];
        }),
      ),
    },
    validate: checkRates,
    onSubmit: async (values) => {
      const target = (values.currency ?? '').trim();
      await saveSettings({
        baseline: settings.baseline ?? null,
        currency: target || null,
        rates: known.flatMap((currency) => {
          const said = (values[`rate ${currency}`] ?? '').trim();
          const read_on = values[`day ${currency}`] ?? '';
          return said && currency !== target ? [{ currency, rate: said, read_on }] : [];
        }),
      });
      onSaved();
    },
  });
  const target = (form.values.currency ?? '').trim();
  return (
    <Form form={form} submitLabel="Save" onCancel={onCancel}>
      <p>
        Costs in different currencies are never added up by themselves. Enter a rate that you have
        read, and its day. The report and the file then name both.
      </p>
      <TextField
        label="Currency of the report"
        hint="Three letters, such as USD. Leave it empty to keep all currencies apart."
        maxLength={3}
        optional
        {...form.field('currency')}
      />
      {known
        .filter((currency) => currency !== target)
        .map((currency) => (
          <fieldset key={currency} className="projects-rate">
            <legend className="nx-sr">{currency}</legend>
            <TextField
              label={`1 ${currency} in ${target || 'the currency of the report'}`}
              inputMode="decimal"
              optional
              {...form.field(`rate ${currency}`)}
            />
            <TextField label="Read on" type="date" optional {...form.field(`day ${currency}`)} />
          </fieldset>
        ))}
    </Form>
  );
}
