/** Limits for projects, model lines, jobs and agents. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  plural,
  Progress,
  parseNumber,
  RadioField,
  SelectField,
  SidePanel,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useId, useState } from 'react';
import { engine } from '../../app/engine';
import { type BudgetRow, money, SCOPES, type Scope } from './text';

/** Alerts go out at these shares of the limit. The engine has the same list. */
const ALERTS = [50, 80, 100];

type Spending = 'both' | 'training' | 'inference';

const SPENDING: Record<Spending, string> = {
  both: 'Training and use',
  training: 'Training only',
  inference: 'Use of models only',
};

const spendingLabel = (row: BudgetRow): string => SPENDING[row.spending ?? 'both'];

function BudgetState({ row }: { row: BudgetRow }) {
  const reached = ALERTS.filter((percent) => row.percent_used >= percent).at(-1) ?? 0;
  if (reached === 100) return <StatusLabel tone="bad">Limit reached</StatusLabel>;
  if (reached === 80) return <StatusLabel tone="warn">Over 80%</StatusLabel>;
  if (reached === 50) return <StatusLabel tone="info">Over 50%</StatusLabel>;
  return <StatusLabel tone="good">Within the limit</StatusLabel>;
}

const columns: Array<Column<BudgetRow>> = [
  { id: 'name', header: 'Budget', cell: (row) => row.name, minWidth: 12, grow: 2 },
  {
    id: 'scope',
    header: 'For',
    cell: (row) => `${SCOPES[row.scope]}: ${row.scope_label}`,
    minWidth: 14,
    grow: 2,
  },
  { id: 'spending', header: 'Covers', cell: spendingLabel, minWidth: 12 },
  {
    id: 'limit',
    header: 'Limit',
    cell: (row) => `${money(row.limit)}${row.period === 'month' ? ' a month' : ' in all'}`,
    align: 'end',
    minWidth: 10,
  },
  { id: 'spent', header: 'Spent', cell: (row) => money(row.spent), align: 'end', minWidth: 7 },
  {
    id: 'held',
    header: 'Under way',
    cell: (row) => money(row.held),
    align: 'end',
    minWidth: 7,
  },
  { id: 'state', header: 'State', cell: (row) => <BudgetState row={row} />, minWidth: 11 },
];

export function Budgets() {
  const [open, setOpen] = useState<BudgetRow | null>(null);
  const [editing, setEditing] = useState<BudgetRow | 'new' | null>(null);
  const budgets = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/cost/budgets', { signal })),
    [],
  );
  const done = () => {
    setOpen(null);
    setEditing(null);
    if (budgets.status !== 'loading') budgets.reload();
  };
  const add = (
    <Button variant="primary" icon="add" onClick={() => setEditing('new')}>
      Set a budget
    </Button>
  );
  return (
    <div className="nx-stack">
      <Load
        state={budgets}
        loadingLabel="Loading the budgets"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={
          <EmptyState title="No budgets yet" action={add}>
            A mistake in a loop can cost thousands. A budget warns at 50% and 80%, and stops paid
            work at 100%.
          </EmptyState>
        }
      >
        {({ items }) => (
          <div className="nx-stack">
            <div className="nx-row">{add}</div>
            <DataTable
              label="Budgets"
              columns={columns}
              rows={items}
              rowId={(row) => row.id}
              onOpenRow={setOpen}
            />
          </div>
        )}
      </Load>
      <SidePanel open={open !== null} title={open?.name ?? ''} onClose={() => setOpen(null)}>
        {open && <Details row={open} onEdit={() => setEditing(open)} onRemoved={done} />}
      </SidePanel>
      <Dialog
        open={editing !== null}
        title={editing === 'new' ? 'Set a budget' : 'Change the budget'}
        onClose={() => setEditing(null)}
      >
        {editing && (
          <BudgetForm
            row={editing === 'new' ? null : editing}
            onSaved={done}
            onCancel={() => setEditing(null)}
          />
        )}
      </Dialog>
    </div>
  );
}

function Details(props: { row: BudgetRow; onEdit: () => void; onRemoved: () => void }) {
  const { row } = props;
  const [removing, setRemoving] = useState(false);
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({ reason: reason.trim() ? null : 'Write down why.' }),
    onSubmit: async ({ reason }) => {
      await unwrap(
        engine.POST('/api/v1/cost/budgets/{budget_id}/remove', {
          params: { path: { budget_id: row.id } },
          body: { reason },
        }),
      );
      props.onRemoved();
    },
  });
  const over = row.percent_used > 100;
  return (
    <div className="nx-stack">
      <Progress label="Spent or under way" value={Math.min(row.percent_used, 100) / 100} />
      {over && (
        <Notice tone="bad" title="More is spent or under way than the limit allows.">
          No new paid work starts. The amount under way is the most that can still be added.
        </Notice>
      )}
      {row.open_entries > 0 && (
        <Notice
          tone="warn"
          title={`${plural(row.open_entries, 'cost has', 'costs have')} no price yet.`}
        >
          The budget cannot count them. Add the price in the price book.
        </Notice>
      )}
      <KeyValueList
        items={[
          { label: 'For', value: `${SCOPES[row.scope]}: ${row.scope_label}` },
          { label: 'Covers', value: spendingLabel(row) },
          { label: 'Limit', value: money(row.limit) },
          {
            label: 'Counts',
            value: row.period === 'month' ? 'Each month, from the 1st at 00:00 UTC' : 'All time',
          },
          { label: 'Spent', value: money(row.spent) },
          { label: 'Under way', value: money(row.held) },
          { label: 'Left', value: money(row.left) },
          {
            label: 'When it is reached',
            value:
              row.when_reached === 'stop'
                ? 'Paid work stops'
                : `From ${row.switch_at_percent}% on, only ${row.cheaper_model} is used. At 100% paid work stops.`,
          },
        ]}
      />
      {removing ? (
        <Form form={form} submitLabel="Remove the limit" onCancel={() => setRemoving(false)}>
          <TextField
            label="Why does this limit go away?"
            hint="The reason is kept in the activity log."
            maxLength={1000}
            {...form.field('reason')}
          />
        </Form>
      ) : (
        <div className="nx-row">
          <Button icon="edit" onClick={props.onEdit}>
            Change the budget
          </Button>
          <Button icon="trash" onClick={() => setRemoving(true)}>
            Remove the budget
          </Button>
        </div>
      )}
    </div>
  );
}

function BudgetForm(props: { row: BudgetRow | null; onSaved: () => void; onCancel: () => void }) {
  const { row } = props;
  const list = useId();
  const [scope, setScope] = useState<Scope>(row?.scope ?? 'project');
  const owners = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/cost/owners', { params: { query: { scope } }, signal })),
    [scope],
  );
  const oldLimit = row ? Number(row.limit.amount_micros) / 1_000_000 : null;
  const goesUp = (limit: string) => oldLimit !== null && (parseNumber(limit) ?? 0) > oldLimit;
  const form = useForm({
    initial: {
      name: row?.name ?? '',
      owner: row?.scope_id ?? '',
      spending: (row?.spending ?? 'both') as Spending,
      period: row?.period ?? 'month',
      limit: oldLimit === null ? '' : String(oldLimit),
      currency: row?.limit.currency ?? 'USD',
      whenReached: row?.when_reached ?? 'stop',
      cheaperModel: row?.cheaper_model ?? '',
      switchAt: String(row?.switch_at_percent ?? 80),
      reason: '',
    },
    validate: (values) => ({
      name: values.name.trim() ? null : 'Enter a name. It is shown when the budget stops work.',
      owner: values.owner.trim() ? null : `Choose the ${SCOPES[scope].toLowerCase()}.`,
      limit: (parseNumber(values.limit) ?? -1) >= 0 ? null : 'Enter an amount of 0 or more.',
      currency: /^[A-Z]{3}$/.test(values.currency.trim())
        ? null
        : 'Use three letters, such as USD.',
      cheaperModel:
        values.whenReached === 'stop' || values.cheaperModel.trim() ? null : 'Enter the model.',
      reason: goesUp(values.limit) && !values.reason.trim() ? 'Write down why it goes up.' : null,
    }),
    onSubmit: async (values) => {
      const known = owners.status === 'ready' ? owners.data.items : [];
      const owner = values.owner.trim();
      await unwrap(
        engine.POST('/api/v1/cost/budgets', {
          body: {
            name: values.name.trim(),
            scope,
            scope_id: known.find((it) => it.label === owner)?.id ?? owner,
            spending: values.spending === 'both' ? null : values.spending,
            period: values.period,
            limit: values.limit.trim().replaceAll(',', ''),
            currency: values.currency.trim(),
            when_reached: values.whenReached,
            cheaper_model: values.whenReached === 'stop' ? null : values.cheaperModel.trim(),
            switch_at_percent: parseNumber(values.switchAt) ?? 80,
            reason: values.reason.trim(),
          },
        }),
      );
      props.onSaved();
    },
  });
  const { values } = form;
  return (
    <Form form={form} submitLabel="Save budget" onCancel={props.onCancel}>
      <TextField label="Name" maxLength={300} {...form.field('name')} />
      {!row && (
        <>
          <SelectField<Scope>
            label="For a"
            value={scope}
            onChange={(next) => {
              setScope(next);
              form.set('owner', '');
            }}
            options={(Object.keys(SCOPES) as Scope[]).map((value) => ({
              value,
              label: SCOPES[value],
            }))}
          />
          <TextField
            label={SCOPES[scope]}
            hint="Choose one that has costs already, or paste the ID of another one."
            list={list}
            {...form.field('owner')}
          />
          <datalist id={list}>
            {owners.status === 'ready' &&
              owners.data.items.map((it) => <option key={it.id} value={it.label} />)}
          </datalist>
          <RadioField<Spending>
            label="Covers"
            options={(Object.keys(SPENDING) as Spending[]).map((value) => ({
              value,
              label: SPENDING[value],
            }))}
            {...form.field('spending')}
          />
          <RadioField<'month' | 'total'>
            label="Counts"
            inline
            options={[
              { value: 'month', label: 'Each month again' },
              { value: 'total', label: 'All time' },
            ]}
            {...form.field('period')}
          />
        </>
      )}
      <div className="nx-row">
        <NumberField label="Limit" {...form.field('limit')} />
        <TextField label="Currency" maxLength={3} {...form.field('currency')} />
      </div>
      <RadioField<'stop' | 'use_cheaper_model'>
        label="When it is reached"
        options={[
          {
            value: 'stop',
            label: 'Stop paid work',
            hint: 'A training run saves a checkpoint first.',
          },
          {
            value: 'use_cheaper_model',
            label: 'Use a cheaper model first',
            hint: 'At 100% paid work still stops.',
          },
        ]}
        {...form.field('whenReached')}
      />
      {values.whenReached === 'use_cheaper_model' && (
        <div className="nx-row">
          <TextField label="Cheaper model" {...form.field('cheaperModel')} />
          <NumberField label="Switch from" unit="%" {...form.field('switchAt')} />
        </div>
      )}
      {goesUp(values.limit) && (
        <TextField
          label="Why does the limit go up?"
          hint="The reason is kept in the activity log."
          maxLength={1000}
          {...form.field('reason')}
        />
      )}
    </Form>
  );
}
