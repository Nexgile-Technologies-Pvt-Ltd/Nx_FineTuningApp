/** What the teacher cost: tokens, GPU hours and hosting, from the ledger (DST-8). */
import type { Schemas } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  formatDuration,
  formatMoney,
  formatNumber,
  Notice,
  plural,
} from '@nexgile/ui';
import { Link } from 'react-router';
import { useFirstOpenPath } from '../../app/open-paths';
import { big, type Run } from './data';

type Cost = Schemas['DistilTeacherCost'];
type Spent = Schemas['DistilSpent'];

interface Row {
  id: string;
  part: string;
  spent: Spent | null;
  cost: string;
}

/** "$1.20 and €3.00". Different currencies are not added up. */
function money(amounts: Cost['total'], open: number): string {
  if (amounts.length === 0) return open > 0 ? 'not known yet' : 'nothing';
  return amounts.map((it) => formatMoney(Number(it.micros), it.currency)).join(' and ');
}

/** Nothing in the ledger is no 0: perhaps the module that asked does not write there. */
function shown(spent: Spent | null, value: (spent: Spent) => string): string {
  if (spent === null) return '';
  return spent.entries === 0 ? 'no data' : value(spent);
}

const COLUMNS: ReadonlyArray<Column<Row>> = [
  { id: 'part', header: 'Part', cell: (it) => it.part, minWidth: 11, grow: 2 },
  {
    id: 'read',
    header: 'Tokens read',
    align: 'end',
    minWidth: 7,
    cell: (it) => shown(it.spent, (spent) => formatNumber(big(spent.input_tokens))),
  },
  {
    id: 'written',
    header: 'Tokens written',
    align: 'end',
    minWidth: 7,
    cell: (it) => shown(it.spent, (spent) => formatNumber(big(spent.output_tokens))),
  },
  {
    id: 'gpu',
    header: 'GPU time',
    align: 'end',
    minWidth: 6,
    cell: (it) =>
      shown(it.spent, ({ gpu_seconds }) =>
        gpu_seconds === '0' ? 'none' : formatDuration(big(gpu_seconds)),
      ),
  },
  { id: 'cost', header: 'Cost', align: 'end', minWidth: 7, cell: (it) => it.cost },
];

export function TeacherCost({ run, cost }: { run: Run; cost: Cost }) {
  const ledger = useFirstOpenPath()('/cost');
  const { answers, scoring, test } = cost;
  if (answers.entries + (scoring?.entries ?? 0) + test.entries === 0) return null;
  const rows: Row[] = [
    ['test', 'Answering the test set', test] as const,
    scoring
      ? (['scoring', 'Scoring the student in the training', scoring] as const)
      : (['answers', 'Writing the training data', answers] as const),
  ].map(([id, part, spent]) => ({
    id,
    part,
    spent,
    cost: shown(spent, () => money(spent.amounts, spent.open_entries)),
  }));
  rows.push({
    id: 'total',
    part: 'Together',
    spent: null,
    cost: money(cost.total, cost.open_entries),
  });
  const several = run.teachers.length > 1;
  return (
    <Card title={`What ${run.teacher_name} cost`}>
      <div className="nx-stack">
        {cost.open_entries > 0 && (
          <Notice
            tone="warn"
            title={`${plural(cost.open_entries, 'entry has', 'entries have')} no price yet`}
          >
            The cost here leaves them out. Add the price under Prices, and it is worked out again.
          </Notice>
        )}
        <DataTable
          label={several ? 'Cost of all teachers' : 'Cost of the teacher'}
          layout="fit"
          columns={COLUMNS}
          rows={rows}
          rowId={(it) => it.id}
        />
        <p className="nx-hint">
          {cost.hosting} Judges and {scoring ? 'the rest of the training' : 'training'} are not part
          of these numbers.
        </p>
        {ledger !== null && <Link to={ledger}>Open all costs</Link>}
      </div>
    </Card>
  );
}
