/** The months for finance: which are closed, what they cost and how many model lines count. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  formatNumber,
  Load,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../../app/engine';
import { CodesForm } from './CodesForm';
import { RuleForm } from './RuleForm';
import { type MonthRow, monthSum } from './words';

function MonthState({ row }: { row: MonthRow }) {
  if (row.closed_at) return <StatusLabel tone="good">Closed</StatusLabel>;
  if (row.cannot_close) return <StatusLabel tone="quiet">Open</StatusLabel>;
  return <StatusLabel tone="info">Ready to close</StatusLabel>;
}

const columns: Array<Column<MonthRow>> = [
  { id: 'month', header: 'Month', cell: (row) => row.label, minWidth: 10, grow: 2 },
  { id: 'state', header: 'State', cell: (row) => <MonthState row={row} />, minWidth: 10 },
  {
    id: 'cost',
    header: 'Cost',
    cell: (row) => monthSum(row.summary),
    align: 'end',
    minWidth: 9,
  },
  {
    id: 'open',
    header: 'Without a price',
    cell: (row) => formatNumber(row.summary.open_entries),
    align: 'end',
    minWidth: 9,
  },
  {
    id: 'lines',
    header: 'Model lines that count',
    cell: (row) => formatNumber(row.summary.counted_lines),
    align: 'end',
    minWidth: 12,
  },
];

export function Months() {
  const navigate = useNavigate();
  const [editing, setEditing] = useState<'codes' | 'rule' | null>(null);
  const months = useRequest((signal) => unwrap(engine.GET('/api/v1/cost/months', { signal })), []);
  const rule = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/cost/counting-rule', { signal })),
    [],
  );
  const done = () => {
    setEditing(null);
    if (rule.status !== 'loading') rule.reload();
    if (months.status !== 'loading') months.reload();
  };
  return (
    <div className="nx-stack">
      <p>
        One file for each month, for your finance system. Closing a month makes it final: its files
        never change again, and a later correction goes into the next month.
      </p>
      <div className="nx-row">
        <Button icon="edit" onClick={() => setEditing('codes')}>
          Change your codes
        </Button>
      </div>
      <Load state={months} loadingLabel="Adding up the months">
        {({ items }) => (
          <DataTable
            label="Months"
            columns={columns}
            rows={items}
            rowId={(row) => row.month}
            onOpenRow={(row) => navigate(`/cost/months/${row.month}`)}
          />
        )}
      </Load>
      <Load state={rule} loadingLabel="Loading the rule">
        {({ rule: current, text }) => (
          <Card title="What counts towards the price of the app">
            <div className="nx-stack">
              <p>{text}</p>
              <p className="nx-hint">
                How the app is priced is not decided yet, so this rule is a setting. It holds for
                every month that is still open.
              </p>
              <div className="nx-row">
                <Button icon="edit" onClick={() => setEditing('rule')}>
                  Change the rule
                </Button>
              </div>
            </div>
            <Dialog
              open={editing === 'rule'}
              title="Change what counts"
              onClose={() => setEditing(null)}
            >
              {editing === 'rule' && (
                <RuleForm rule={current} onSaved={done} onCancel={() => setEditing(null)} />
              )}
            </Dialog>
          </Card>
        )}
      </Load>
      <Dialog
        open={editing === 'codes'}
        title="Codes of your finance system"
        onClose={() => setEditing(null)}
      >
        {editing === 'codes' && <CodesForm onSaved={done} onCancel={() => setEditing(null)} />}
      </Dialog>
    </div>
  );
}
