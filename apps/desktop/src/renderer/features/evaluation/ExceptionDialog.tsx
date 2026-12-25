/** Lets the models of a line repeat a text, such as a law or a standard sentence (EVL-11). */
import { unwrap } from '@nexgile/api-client';
import { Dialog, Form, TextAreaField, TextField, useForm } from '@nexgile/ui';
import { engine } from '../../app/engine';

interface Props {
  /** What the text field starts with. The dialog is closed while this is null. */
  text: string | null;
  lineId: string;
  onClose: () => void;
  onSaved?: () => void;
}

export function ExceptionDialog({ text, ...rest }: Props) {
  return (
    <Dialog open={text !== null} title="Allow a text" onClose={rest.onClose}>
      <ExceptionForm text={text ?? ''} {...rest} />
    </Dialog>
  );
}

function ExceptionForm({ text, lineId, onClose, onSaved }: Props & { text: string }) {
  const form = useForm({
    initial: { text, reason: '' },
    validate: (values) => ({
      text: values.text.trim() ? undefined : 'Enter the text that a model may repeat.',
      reason: values.reason.trim() ? undefined : 'Say why a model may repeat this text.',
    }),
    onSubmit: async ({ text: chosen, reason }) => {
      await unwrap(
        engine.POST('/api/v1/evaluation/lines/{line_id}/leak-exceptions', {
          params: { path: { line_id: lineId } },
          body: { text: chosen.trim(), reason: reason.trim() },
        }),
      );
      onSaved?.();
      onClose();
    },
  });
  return (
    <Form form={form} submitLabel="Allow this text" onCancel={onClose}>
      <TextAreaField
        label="Text"
        hint="Use this for a text that everybody knows, such as a law or a standard sentence. Every report of this model line leaves it out from now on, the older ones too."
        rows={6}
        maxLength={20_000}
        {...form.field('text')}
      />
      <TextField label="Reason" maxLength={2000} {...form.field('reason')} />
    </Form>
  );
}
