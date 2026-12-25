/** What each tuned model saved in a month, after everything that it cost. A loss comes first. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  SelectField,
  StatusLabel,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { engine } from '../../../app/engine';
import { SaveButton } from '../SaveButton';
import { SpreadForm } from './SpreadForm';
import {
  amountsOf,
  DEDUCTIONS,
  digitsFor,
  exact,
  headline,
  isLoss,
  minus,
  type Saving,
  type SavingsMonth,
  type Sum,
  usualMonth,
} from './words';

export function Savings() {
  const [address, setAddress] = useSearchParams();
  const months = useRequest((signal) => unwrap(engine.GET('/api/v1/cost/months', { signal })), []);
  return (
    <Load state={months} loadingLabel="Loading the months">
      {({ items }) => {
        const wanted = address.get('month');
        const month = items.some((it) => it.month === wanted) ? (wanted ?? '') : usualMonth(items);
        return (
          <div className="nx-stack">
            <Toolbar label="Month">
              <SelectField<string>
                label="Month"
                value={month}
                onChange={(next) => setAddress({ view: 'savings', month: next }, { replace: true })}
                options={items.map((it) => ({ value: it.month, label: it.label }))}
              />
            </Toolbar>
            <OneMonth key={month} month={month} />
          </div>
        );
      }}
    </Load>
  );
}

function OneMonth({ month }: { month: string }) {
  const params = { path: { month } };
  const found = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/cost/savings/{month}', { params, signal })),
    [month],
  );
  const reload = () => {
    if (found.status !== 'loading') found.reload();
  };
  const page = () =>
    unwrap(engine.GET('/api/v1/cost/savings/{month}/page', { params, parseAs: 'text' }));
  const table = () =>
    unwrap(engine.GET('/api/v1/cost/savings/{month}/savings.csv', { params, parseAs: 'text' }));
  return (
    <Load state={found} loadingLabel="Working out the savings">
      {(data) => {
        const name = `Net savings ${month}${data.is_over ? '' : ' not over'}`;
        return (
          <div className="nx-stack">
            {!data.is_over && (
              <Notice tone="info" title={`${data.label} is not over.`}>
                The answers count up to now, and the cost of making a model with its part of the
                whole month.
              </Notice>
            )}
            {data.sums.map((sum) => (
              <SumCard key={sum.net.currency} sum={sum} label={data.label} />
            ))}
            <Lines data={data} />
            {data.lines.length > 0 && (
              <div className="nx-row">
                <SaveButton name={`${name}.html`} type="text/html" load={page}>
                  Save the report for finance (web page)
                </SaveButton>
                <SaveButton name={`${name}.csv`} load={table}>
                  Save the numbers (CSV)
                </SaveButton>
              </div>
            )}
            <Method data={data} onChanged={reload} />
          </div>
        );
      }}
    </Load>
  );
}

function SumCard({ sum, label }: { sum: Sum; label: string }) {
  const digits = digitsFor(amountsOf(sum));
  return (
    <Card title={headline(sum, label)}>
      <KeyValueList
        items={[
          { label: 'Cost before', value: exact(sum.old_cost, digits) },
          { label: 'Cost of the answers', value: exact(minus(sum.answers_cost), digits) },
          { label: 'Gross saving', value: exact(sum.gross, digits) },
          ...sum.deductions.map((it) => ({
            label: DEDUCTIONS[it.kind],
            value: exact(minus(it.amount), digits),
          })),
          { label: 'Net saving', value: <strong>{exact(sum.net, digits)}</strong> },
        ]}
      />
    </Card>
  );
}

function State({ row }: { row: Saving }) {
  if (row.state === 'no_baseline') return <StatusLabel tone="warn">No baseline</StatusLabel>;
  if (row.state === 'traffic_unknown') {
    return <StatusLabel tone="warn">Requests not known</StatusLabel>;
  }
  if (isLoss(row.net)) return <StatusLabel tone="bad">Loss</StatusLabel>;
  if (row.is_at_most) return <StatusLabel tone="warn">At most this</StatusLabel>;
  return <StatusLabel tone="good">Saved</StatusLabel>;
}

function columns(digits: 2 | 6): Array<Column<Saving>> {
  const amount = (value: Saving['net']) => (value ? exact(value, digits) : 'No number');
  return [
    { id: 'line', header: 'Model line', cell: (row) => row.line.label, minWidth: 12, grow: 3 },
    { id: 'state', header: 'Result', cell: (row) => <State row={row} />, minWidth: 11 },
    {
      id: 'requests',
      header: 'Requests',
      cell: (row) => (row.net ? formatNumber(row.requests) : 'No number'),
      align: 'end',
      minWidth: 8,
    },
    {
      id: 'gross',
      header: 'Gross saving',
      cell: (row) => amount(row.gross),
      align: 'end',
      minWidth: 9,
    },
    {
      id: 'deductions',
      header: 'Deductions',
      cell: (row) =>
        amount(
          row.gross &&
            row.net && {
              ...row.net,
              amount_micros: String(
                Number(row.net.amount_micros) - Number(row.gross.amount_micros),
              ),
            },
        ),
      align: 'end',
      minWidth: 9,
    },
    {
      id: 'net',
      header: 'Net saving',
      cell: (row) => <strong>{amount(row.net)}</strong>,
      align: 'end',
      minWidth: 9,
    },
  ];
}

function Lines({ data }: { data: SavingsMonth }) {
  const navigate = useNavigate();
  if (data.lines.length === 0) {
    return (
      <EmptyState title={`No savings in ${data.label}`}>
        A model line is listed here when its tuned model answers requests, or when training,
        examples or evaluation cost something.
      </EmptyState>
    );
  }
  return (
    <DataTable
      label={`Net savings in ${data.label}`}
      columns={columns(digitsFor(data.lines.flatMap(amountsOf)))}
      rows={data.lines}
      rowId={(row) => row.line.id}
      onOpenRow={(row) => navigate(`/cost/savings/${data.month}/${row.line.id}`)}
    />
  );
}

function Method({ data, onChanged }: { data: SavingsMonth; onChanged: () => void }) {
  const [changing, setChanging] = useState(false);
  return (
    <Card title="How this is calculated">
      <div className="nx-stack">
        <p>
          Gross saving = cost before - cost of the answers. Net saving = gross saving - each
          deduction.
        </p>
        <KeyValueList items={data.method.map((it) => ({ label: it.name, value: it.text }))} />
        <div className="nx-row">
          <Button icon="edit" onClick={() => setChanging(true)}>
            Change how training is spread
          </Button>
        </div>
        <Dialog
          open={changing}
          title="Spread the cost of making a model"
          onClose={() => setChanging(false)}
        >
          {changing && (
            <SpreadForm
              months={data.spread_months}
              onCancel={() => setChanging(false)}
              onSaved={() => {
                setChanging(false);
                onChanged();
              }}
            />
          )}
        </Dialog>
      </div>
    </Card>
  );
}
