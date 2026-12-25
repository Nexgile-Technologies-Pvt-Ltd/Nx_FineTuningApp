/** A named person goes on although the test says no, with a reason and a last day. The same rules
 * hold as for a "no" of the fit check. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Dialog,
  Form,
  formatDate,
  Notice,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { engine } from '../../app/engine';

export type Override = Schemas['DistilOverrideView'];
type Kind = Override['kind'];

const KINDS: ReadonlyArray<{ value: Kind; label: string }> = [
  { value: 'privacy', label: 'Privacy: the data must stay here' },
  { value: 'speed', label: 'Speed: answers must come faster' },
  { value: 'control', label: 'Control: the model must not change by itself' },
  { value: 'cost', label: 'Cost: we expect other numbers' },
  { value: 'other', label: 'Another reason' },
];

/** The longest time that the engine allows. */
const MOST_DAYS = 90;

/** The day a number of days from now, such as "2026-12-25". The engine counts days in UTC. */
const dayIn = (days: number): string =>
  new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);

export function OverruleDialog(props: { runId: string; onClose: () => void; onDone: () => void }) {
  const { runId, onClose, onDone } = props;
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
        engine.POST('/api/v1/distill/runs/{run_id}/overrule', {
          params: { path: { run_id: runId } },
          body: { kind, ...values },
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Overrule the test" onClose={onClose}>
      <Form form={form} submitLabel="Overrule the test" onCancel={onClose}>
        <p>
          The teacher then answers the prompts, and that costs money. Until the last day, the same
          result does not stop these two models again. Everybody can read who decided this and why.
        </p>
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

/** Who decided it, on every later screen of the run. */
export function Overruled({ it }: { it: Override }) {
  return (
    <Notice
      tone="warn"
      title={`${it.approver} overruled this ${it.from_fit_check ? 'in the fit check' : 'test'}, until ${formatDate(it.ends_on)}`}
    >
      {it.reason}
      {it.closed_because && ` It has ended: ${it.closed_because}`}
    </Notice>
  );
}
