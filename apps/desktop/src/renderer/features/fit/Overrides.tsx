/** A named person overrules a "no", with a reason and a last day. It stays on the record. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  Form,
  formatDate,
  formatDateTime,
  Load,
  SelectField,
  StatusLabel,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { dayIn } from './days';

type Override = Schemas['FitOverrideView'];
type Kind = Override['kind'];

const KINDS: ReadonlyArray<{ value: Kind; label: string }> = [
  { value: 'privacy', label: 'Privacy: the data must stay here' },
  { value: 'speed', label: 'Speed: answers must come faster' },
  { value: 'control', label: 'Control: the model must not change by itself' },
  { value: 'cost', label: 'Cost: we expect other numbers' },
  { value: 'other', label: 'Another reason' },
];
const kindOf = (kind: Kind): string => KINDS.find((it) => it.value === kind)?.label ?? kind;

/** The longest time that the engine allows. */
const MOST_DAYS = 90;

export function OverruleButton({ lineId, onDone }: { lineId: string; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button onClick={() => setOpen(true)}>Overrule this</Button>
      {open && (
        <OverruleDialog
          lineId={lineId}
          onClose={() => setOpen(false)}
          onDone={() => {
            setOpen(false);
            onDone();
          }}
        />
      )}
    </>
  );
}

function OverruleDialog(props: { lineId: string; onClose: () => void; onDone: () => void }) {
  const { lineId, onClose, onDone } = props;
  const form = useForm<{ approver: string; kind: Kind | ''; reason: string; ends_on: string }>({
    initial: { approver: '', kind: '', reason: '', ends_on: dayIn(30) },
    validate: (values) => ({
      approver: values.approver.trim() ? null : 'Enter the name of the person.',
      kind: values.kind ? null : 'Choose a reason.',
      reason: values.reason.trim() ? null : 'Write why it is worth it.',
      ends_on:
        values.ends_on >= dayIn(0) && values.ends_on <= dayIn(MOST_DAYS)
          ? null
          : `Choose a day in the next ${MOST_DAYS} days.`,
    }),
    onSubmit: async ({ kind, ...values }) => {
      if (!kind) return;
      await unwrap(
        engine.POST('/api/v1/fit/overrides', { body: { line_id: lineId, kind, ...values } }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Overrule the “no”" onClose={onClose}>
      <Form form={form} submitLabel="Overrule the “no”" onCancel={onClose}>
        <p>Runs may then start until the last day. Everybody can read who decided this and why.</p>
        <TextField
          label="Who answers for this"
          hint="First and last name."
          {...form.field('approver')}
          maxLength={200}
        />
        <SelectField<Kind>
          label="Main reason"
          placeholder="Choose a reason"
          {...form.field('kind')}
          options={KINDS}
        />
        <TextAreaField
          label="Why it is worth it"
          {...form.field('reason')}
          rows={3}
          maxLength={2000}
        />
        <TextField
          label="Last day"
          type="date"
          min={dayIn(0)}
          max={dayIn(MOST_DAYS)}
          hint={`At most ${MOST_DAYS} days from now. It can be renewed.`}
          {...form.field('ends_on')}
        />
      </Form>
    </Dialog>
  );
}

function StateOf({ it }: { it: Override }) {
  if (it.active) return <StatusLabel tone="warn">Counts now</StatusLabel>;
  return <StatusLabel tone="quiet">{it.closed_at ? 'Closed' : 'Ended'}</StatusLabel>;
}

const COLUMNS: ReadonlyArray<Column<Override>> = [
  { id: 'state', header: 'State', cell: (it) => <StateOf it={it} /> },
  { id: 'approver', header: 'Who', cell: (it) => it.approver },
  { id: 'kind', header: 'Main reason', cell: (it) => kindOf(it.kind) },
  { id: 'reason', header: 'Why', cell: (it) => it.reason },
  { id: 'created', header: 'Recorded', cell: (it) => formatDateTime(it.created_at) },
  { id: 'ends', header: 'Last day', cell: (it) => formatDate(it.ends_on) },
  { id: 'closed', header: 'Closed because', cell: (it) => it.closed_because ?? '' },
];

/** Nothing at all when nobody has ever overruled a "no" of this line. */
export function Overrides(props: { lineId: string; round: number; onChanged: () => void }) {
  const { lineId, round, onChanged } = props;
  const [ending, setEnding] = useState(false);
  const overrides = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/fit/overrides', { params: { query: { line_id: lineId } }, signal }),
      ),
    [lineId, round],
  );
  if (overrides.status === 'ready' && overrides.data.length === 0) return null;
  return (
    <Load state={overrides} loadingLabel="Loading the overrides">
      {(all) => {
        const active = all.find((it) => it.active);
        return (
          <Card
            title="Who overruled the “no”"
            actions={active && <Button onClick={() => setEnding(true)}>End the override</Button>}
          >
            <DataTable
              label="Overrides"
              layout="fit"
              columns={COLUMNS}
              rows={all}
              rowId={(it) => it.id}
            />
            {ending && active && (
              <EndDialog
                override={active}
                onClose={() => setEnding(false)}
                onDone={() => {
                  setEnding(false);
                  onChanged();
                }}
              />
            )}
          </Card>
        );
      }}
    </Load>
  );
}

function EndDialog(props: { override: Override; onClose: () => void; onDone: () => void }) {
  const { override, onClose, onDone } = props;
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({ reason: reason.trim() ? null : 'Write why it no longer counts.' }),
    onSubmit: async (body) => {
      await unwrap(
        engine.POST('/api/v1/fit/overrides/{override_id}/end', {
          params: { path: { override_id: override.id } },
          body,
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="End the override" onClose={onClose}>
      <Form form={form} submitLabel="End the override" onCancel={onClose}>
        <p>New runs are then blocked again. A run that is going now is not stopped.</p>
        <TextAreaField label="Why" {...form.field('reason')} rows={2} maxLength={2000} />
      </Form>
    </Dialog>
  );
}
