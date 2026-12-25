/** The rows behind a figure of the home screen. The figure is the sum of them. */
import { unwrap } from '@nexgile/api-client';
import {
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  NO_VALUE,
  useRequest,
} from '@nexgile/ui';
import type { ReactNode } from 'react';
import { engine } from '../../app/engine';
import {
  digitsFor,
  type HomeRow,
  type HomeSums,
  type HomeValue,
  hoursOf,
  KINDS,
  micros,
  type Money,
  moneyIn,
  paidWords,
  tokensOf,
} from './home-words';

export type Figure = 'tokens' | 'cost' | 'tuned' | 'saving';

export const FIGURES: Record<Figure, string> = {
  tokens: 'Tokens processed',
  cost: 'Inference cost',
  tuned: 'On tuned models',
  saving: 'Savings',
};

const what: ReadonlyArray<Column<HomeRow>> = [
  {
    id: 'model',
    header: 'Model or GPU',
    cell: (row) => <bdi>{row.model ?? KINDS[row.kind]}</bdi>,
    minWidth: 10,
    grow: 3,
  },
  { id: 'kind', header: 'Kind', cell: (row) => KINDS[row.kind], minWidth: 8 },
  {
    id: 'line',
    header: 'Model line',
    cell: (row) => <bdi>{row.line ?? 'None'}</bdi>,
    minWidth: 8,
    grow: 2,
  },
];

function amount(
  id: string,
  header: string,
  read: (sums: HomeSums) => number,
  show: (sums: HomeSums) => ReactNode = (sums) => formatNumber(read(sums)),
): Column<HomeRow> {
  return {
    id,
    header,
    cell: ({ sums }) => show(sums),
    align: 'end',
    minWidth: 7.5,
    sortValue: ({ sums }) => read(sums),
  };
}

type Show = (amount: Money | null | undefined) => string;
type Part = 'would_cost' | 'did_cost' | 'saving';
type Table = Record<Figure, ReadonlyArray<Column<HomeRow>>>;

const requests = amount('requests', 'Requests', (sums) => sums.requests);

const hours = amount('hours', 'GPU hours', hoursOf, (sums) =>
  hoursOf(sums) > 0 ? formatNumber(hoursOf(sums), { maximumFractionDigits: 1 }) : '',
);

const noPrice = amount('no-price', 'No price', (sums) => sums.requests_without_price);

const withMoney = (id: string, header: string, pick: Part, show: Show): Column<HomeRow> =>
  amount(
    id,
    header,
    (sums) => micros(sums[pick]),
    (sums) => show(sums[pick]),
  );

/** A column for each currency, so that the amounts under each other can be added up. */
function costs(all: readonly Money[], show: Show): Array<Column<HomeRow>> {
  if (all.length < 2) {
    return [
      amount(
        'cost',
        'Cost',
        (sums) => micros(sums.paid[0]),
        (sums) => paidWords(sums, show),
      ),
    ];
  }
  const paidIn = (currency: string, sums: HomeSums) =>
    sums.paid.find((one) => one.currency === currency);
  return all.map(({ currency }) =>
    amount(
      currency,
      `In ${currency}`,
      (sums) => micros(paidIn(currency, sums)),
      (sums) => {
        const paid = paidIn(currency, sums);
        return paid ? show(paid) : '';
      },
    ),
  );
}

const columnsOf = (show: Show, total: HomeSums): Table => ({
  tokens: [
    ...what,
    requests,
    amount('input', 'Input', (sums) => Number(sums.input_tokens)),
    amount('output', 'Output', (sums) => Number(sums.output_tokens)),
    amount('tokens', 'Tokens', tokensOf),
  ],
  cost: [
    ...what,
    requests,
    ...(Number(total.gpu_seconds) > 0 ? [hours] : []),
    ...(total.requests_without_price > 0 ? [noPrice] : []),
    ...costs(total.paid, show),
  ],
  tuned: [...what, requests],
  saving: [
    ...what,
    amount('compared', 'Compared', (sums) => sums.compared),
    withMoney('would', 'Baseline', 'would_cost', show),
    withMoney('did', 'Paid', 'did_cost', show),
    withMoney('saving', 'Saving', 'saving', show),
  ],
});

function totalsOf(figure: Figure, value: HomeValue, show: Show) {
  const { total } = value;
  switch (figure) {
    case 'tokens':
      return [
        { label: 'Requests', value: formatNumber(total.requests) },
        { label: 'Input', value: formatNumber(Number(total.input_tokens)) },
        { label: 'Output', value: formatNumber(Number(total.output_tokens)) },
        { label: 'Tokens', value: formatNumber(tokensOf(total)) },
      ];
    case 'cost':
      return [
        { label: 'Cost', value: paidWords(total, show) },
        ...(value.paid_in_one && total.paid.length > 1
          ? [{ label: 'In one currency, with your rates', value: show(value.paid_in_one) }]
          : []),
        { label: 'Requests without a price', value: formatNumber(total.requests_without_price) },
      ];
    case 'tuned':
      return [
        { label: 'On tuned models', value: formatNumber(value.tuned_requests) },
        { label: 'Requests that a model got', value: formatNumber(value.routed_requests) },
      ];
    case 'saving':
      return [
        { label: 'Compared requests', value: formatNumber(total.compared) },
        { label: 'With the baseline', value: show(total.would_cost) },
        { label: 'Paid', value: show(total.did_cost) },
        { label: 'Saving', value: show(total.saving) },
      ];
  }
}

export function RowsBehind({ figure, value }: { figure: Figure; value: HomeValue }) {
  // The rows must add up to the figure. A GPU has no tokens, and the share is about requests that
  // reached a model.
  const left: ReadonlyArray<HomeRow['kind']> =
    figure === 'tuned' ? ['gpu', 'none'] : figure === 'tokens' ? ['gpu'] : [];
  const rows = value.rows.filter((row) => !left.includes(row.kind));
  const { paid, would_cost, did_cost } = value.total;
  const amounts = figure === 'cost' ? paid : [would_cost, did_cost];
  const digits = digitsFor(Math.max(0, ...amounts.map(micros)));
  const show: Show = (one) => moneyIn(digits, one);
  return (
    <div className="nx-stack">
      <h3>The sum of these rows</h3>
      <KeyValueList items={totalsOf(figure, value, show)} />
      <DataTable
        label={`Rows behind: ${FIGURES[figure]}`}
        columns={columnsOf(show, value.total)[figure]}
        rows={rows}
        rowId={(row) => row.id}
        whenEmpty={<EmptyState title="No requests">There was no traffic.</EmptyState>}
      />
      {(figure === 'cost' || figure === 'saving') && (
        <p className="nx-hint">
          Amounts are rounded to be read here. The file has every digit, so its rows add up exactly.
        </p>
      )}
    </div>
  );
}

/** One day or week of the chart. */
export function RowsOfStep({
  step,
  query,
}: {
  step: string;
  query: Readonly<Record<string, string>>;
}) {
  const key = JSON.stringify(query);
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/home/value', {
          params: { query: { ...(JSON.parse(key) as Record<string, string>), step } },
          signal,
        }),
      ),
    [key, step],
  );
  return (
    <Load state={found} loadingLabel="Loading the rows">
      {(value) => <RowsBehind figure="saving" value={value} />}
    </Load>
  );
}

export const shareWords = (value: HomeValue): string =>
  value.routed_requests > 0 ? formatShare(value.tuned_requests / value.routed_requests) : NO_VALUE;
