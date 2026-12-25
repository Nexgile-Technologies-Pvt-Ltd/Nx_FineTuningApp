import { unwrap } from '@nexgile/api-client';
import { announce, Dialog, Form, TextAreaField, TextField, useForm } from '@nexgile/ui';
import { engine } from '../../../app/engine';

/** A term that a person knows. It is confirmed at once. */
export function AddTerm(props: {
  open: boolean;
  projectId: string;
  onClose: () => void;
  onAdded: () => void;
}) {
  return (
    <Dialog open={props.open} title="Add a term" onClose={props.onClose}>
      <Fields {...props} />
    </Dialog>
  );
}

function Fields(props: { projectId: string; onClose: () => void; onAdded: () => void }) {
  const form = useForm({
    initial: { text: '', definition: '' },
    validate: ({ text }) => ({ text: text.trim() ? null : 'Type the term.' }),
    onSubmit: async ({ text, definition }) => {
      await unwrap(
        engine.POST('/api/v1/curation/map/terms', {
          body: { project_id: props.projectId, text, definition },
        }),
      );
      announce('The term is added and confirmed.');
      props.onAdded();
    },
  });
  return (
    <Form form={form} submitLabel="Add the term" onCancel={props.onClose}>
      <TextField
        label="Term"
        hint="As it stands in your documents. If the word has two meanings, add it twice."
        {...form.field('text')}
      />
      <TextAreaField label="What it means" rows={3} optional {...form.field('definition')} />
    </Form>
  );
}
