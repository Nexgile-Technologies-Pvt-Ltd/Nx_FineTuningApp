/** Does a tuned model that is live still pay? The calculation is on the screen, and nothing is switched. */
import type { Schemas } from '@nexgile/api-client';
import { Card, type Column, DataTable, formatDate, formatDateTime, StatusLabel } from '@nexgile/ui';
import { money } from '../estimate/ResultView';
import { ADVICE, type Advice } from './words';

type CostLine = Schemas['FitCostLine'];

export function AdviceCard(props: { advice: Advice; checkedAt: string | undefined }) {
  const { advice, checkedAt } = props;
  const { label, tone } = ADVICE[advice.outcome];
  return (
    <Card title={advice.headline} actions={<StatusLabel tone={tone}>{label}</StatusLabel>}>
      <AdviceView advice={advice} />
      {checkedAt && (
        <p className="nx-hint">
          Worked out on {formatDateTime(checkedAt)}, with the prices of then.
        </p>
      )}
    </Card>
  );
}

const COLUMNS: ReadonlyArray<Column<CostLine>> = [
  { id: 'name', header: 'A month with', grow: 2, cell: (it) => it.name },
  { id: 'amount', header: 'Cost', align: 'end', cell: (it) => money(it.amount) },
  { id: 'how', header: 'How it is worked out', grow: 4, cell: (it) => it.how },
  {
    id: 'source',
    header: 'Price from',
    grow: 2,
    cell: (it) =>
      it.source_url ? (
        <a href={it.source_url} target="_blank" rel="noreferrer">
          Source, read on {formatDate(it.read_on)}
        </a>
      ) : (
        'entered by hand'
      ),
  },
];

export function AdviceView({ advice }: { advice: Advice }) {
  const { tuned, others, difference } = advice;
  const cheapest = others[0];
  return (
    <div className="nx-stack">
      <p>{advice.detail}</p>
      <p>
        <strong>Next step:</strong> {advice.next_step}
      </p>
      {tuned && cheapest && difference && (
        <>
          <p>{advice.volume}</p>
          <DataTable
            label={`What a month costs with ${advice.version_name} and without it`}
            layout="fit"
            columns={COLUMNS}
            rows={[tuned, ...others]}
            rowId={(it) => it.name}
          />
          <p>
            {money(tuned.amount)} for {tuned.name} less {money(cheapest.amount)} for {cheapest.name}{' '}
            is a difference of <strong>{money(difference)}</strong> a month.
          </p>
        </>
      )}
      {advice.notes.length > 0 && (
        <ul className="nx-hint">
          {advice.notes.map((it) => (
            <li key={it}>{it}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
