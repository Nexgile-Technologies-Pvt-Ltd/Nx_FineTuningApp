/** An estimate in words and in three cases. */
import {
  Card,
  type Column,
  DataTable,
  formatCompact,
  formatMoney,
  formatNumber,
  KeyValueList,
  Notice,
  StatusLabel,
  type Tone,
} from '@nexgile/ui';
import type { Schemas } from '@nexgile/api-client';
import type { ReactNode } from 'react';
import type { Result } from './values';

type Case = Schemas['FitCase'];

export const OUTCOMES: Record<Result['outcome'], { label: string; tone: Tone }> = {
  pays: { label: 'Pays back', tone: 'good' },
  uncertain: { label: 'Uncertain', tone: 'warn' },
  does_not_pay: { label: 'Does not pay back', tone: 'bad' },
  unknown: { label: 'A number is missing', tone: 'quiet' },
};

export function Outcome({ outcome }: { outcome: Result['outcome'] }) {
  const { label, tone } = OUTCOMES[outcome];
  return <StatusLabel tone={tone}>{label}</StatusLabel>;
}

export const money = (amount: Schemas['Money']): string =>
  formatMoney(Number(amount.amount_micros), amount.currency);

const CASES: ReadonlyArray<{ name: Case['name']; label: string }> = [
  { name: 'low', label: 'Low' },
  { name: 'expected', label: 'Expected' },
  { name: 'high', label: 'High' },
];

/** One line of the table for each number, so that the three cases stand side by side. */
const NUMBERS: ReadonlyArray<{ label: string; of: (it: Case) => string }> = [
  { label: 'Tokens a month', of: (it) => formatCompact(Number(it.volume)) },
  { label: 'GPUs', of: (it) => formatNumber(it.gpus) },
  { label: 'Cost of these tokens today', of: (it) => money(it.replaced_per_month) },
  { label: 'Cost of the GPUs', of: (it) => money(it.serving_per_month) },
  { label: 'Saving a month', of: (it) => money(it.saving_per_month) },
  { label: 'One-time cost', of: (it) => money(it.one_time) },
  {
    label: 'Pays back after',
    of: (it) =>
      it.payback_months === null ? 'never' : `${formatNumber(it.payback_months)} months`,
  },
];

function columnsFor(cases: Case[]): Column<(typeof NUMBERS)[number]>[] {
  return [
    { id: 'number', header: 'Each month', grow: 2, cell: (row) => row.label },
    ...CASES.flatMap(({ name, label }) => {
      const found = cases.find((it) => it.name === name);
      return found
        ? [
            {
              id: name,
              header: label,
              align: 'end' as const,
              cell: (row: (typeof NUMBERS)[number]) => row.of(found),
            },
          ]
        : [];
    }),
  ];
}

export function ResultView(props: { result: Result; months: number; children?: ReactNode }) {
  const { result, months, children } = props;
  const expected = result.cases.find((it) => it.name === 'expected');
  return (
    <div className="nx-stack">
      <Card title={result.headline} actions={<Outcome outcome={result.outcome} />}>
        <p>{result.detail}</p>
        <p>
          <strong>Next step:</strong> {result.next_step}
        </p>
      </Card>
      {result.questions.length > 0 && result.outcome !== 'does_not_pay' && (
        <Notice tone="info" title="These numbers are missing">
          <ul>
            {result.questions.map((it) => (
              <li key={it.about}>
                {it.text} {it.next_step}
              </li>
            ))}
          </ul>
        </Notice>
      )}
      {result.cases.length > 0 && (
        <DataTable
          label="Three cases"
          layout="fit"
          columns={columnsFor(result.cases)}
          rows={NUMBERS}
          rowId={(it) => it.label}
        />
      )}
      <KeyValueList
        items={[
          {
            label: 'Needed to cover the GPUs',
            value: result.break_even?.text ?? 'not known yet',
          },
          {
            label: `Needed to pay back in ${months} months`,
            value: result.break_even_with_training?.text ?? 'not known yet',
          },
          { label: 'GPUs', value: result.gpu_note },
          ...(expected && expected.busy_percent !== null
            ? [
                {
                  label: 'Paid GPU time in use',
                  value: `${formatNumber(expected.busy_percent)}%. The rest is idle, and it is in the cost.`,
                },
              ]
            : []),
          ...[result.replaced_price, result.gpu_price].flatMap((price) =>
            price
              ? [
                  {
                    label: price.per === 'GPU hour' ? 'Price of a GPU' : 'Price today',
                    value: (
                      <>
                        {money(price.amount)} for {price.per === 'GPU hour' ? 'an hour' : price.per}
                        . {price.text}.{' '}
                        {price.source_url && (
                          <a href={price.source_url} target="_blank" rel="noreferrer">
                            Source, read on {price.read_on}
                          </a>
                        )}
                      </>
                    ),
                  },
                ]
              : [],
          ),
        ]}
      />
      {children}
      <Card title="What this assumes">
        <ul>
          {result.assumptions.map((it) => (
            <li key={it}>{it}</li>
          ))}
        </ul>
      </Card>
      <Card title="Left out of the sum">
        <ul>
          {result.left_out.map((it) => (
            <li key={it}>{it}</li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
