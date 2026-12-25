/** Smaller decisions about a removal: cancel it, end it, another way for a model line (MON-9). */
import { unwrap } from '@nexgile/api-client';
import { Dialog, Form, RadioField, TextAreaField, TextField, useForm } from '@nexgile/ui';
import { engine } from '../../app/engine';
import { choicesFor } from './DecideRemoval';
import { endOfDay, type LineChoice, type RemovalLine, wrongDay } from './removals';

interface Props {
  removalId: string;
  onClose: () => void;
  onSaved: () => void;
}

export function CancelRemovalDialog({ removalId, onClose, onSaved }: Props) {
  const form = useForm({
    initial: { reason: '' },
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/removals/{removal_id}/cancel', {
          params: { path: { removal_id: removalId } },
          body: { reason: values.reason.trim() },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title="Cancel the removal" onClose={onClose}>
      <Form form={form} submitLabel="Cancel the removal" cancelLabel="Go back" onCancel={onClose}>
        <p>Nothing was deleted yet, and everything stays as it is. The app forgets the names.</p>
        <TextAreaField label="Reason" optional maxLength={2000} {...form.field('reason')} />
      </Form>
    </Dialog>
  );
}

export function EndWithRestDialog({ removalId, onClose, onSaved }: Props) {
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/removals/{removal_id}/end-with-rest', {
          params: { path: { removal_id: removalId } },
          body: { reason: values.reason.trim() },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title="End it although something is left" onClose={onClose}>
      <Form form={form} submitLabel="End the removal" onCancel={onClose}>
        <p>The report names what the app could not delete. It does not try again after this.</p>
        <TextAreaField
          label="Reason"
          hint="For example who deletes the rest by hand. It is kept in the report."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}

export function ChooseAgainDialog(props: Props & { line: RemovalLine }) {
  const { removalId, line, onClose, onSaved } = props;
  const form = useForm({
    initial: { choice: line.choice ?? ('' as LineChoice | ''), day: '', reason: '' },
    validate: (values) => ({
      choice: values.choice ? null : 'Choose one.',
      day: values.choice === 'keep' ? wrongDay(values.day) : null,
      reason: values.reason.trim() ? null : 'Write a reason.',
    }),
    onSubmit: async (values) => {
      if (!values.choice) return;
      await unwrap(
        engine.POST('/api/v1/monitoring/removals/{removal_id}/lines/{line_id}', {
          params: { path: { removal_id: removalId, line_id: line.line_id } },
          body: {
            choice: values.choice,
            until: values.choice === 'keep' ? endOfDay(values.day) : null,
            reason: values.reason.trim(),
          },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title={`Another way for ${line.line_name}`} onClose={onClose}>
      <Form form={form} submitLabel="Do it this way" onCancel={onClose}>
        <RadioField
          label="What happens to its affected versions?"
          options={choicesFor(line)}
          {...form.field('choice')}
        />
        {form.values.choice === 'keep' && (
          <TextField label="Last day" type="date" {...form.field('day')} />
        )}
        <TextAreaField
          label="Reason"
          hint="It is kept with your name in the report and in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}
