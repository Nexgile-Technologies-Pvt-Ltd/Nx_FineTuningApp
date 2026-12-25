import {
  ErrorState,
  Form,
  plural,
  RadioField,
  SelectField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type Added, addToDataset, loadDrafts, type RowKind } from './answers';

interface Props {
  projectId: string;
  /** How many accepted answers are in no dataset yet. */
  ready: number;
  onDone: (added: Added) => void;
  onCancel: () => void;
}

const NEW = 'new';

/** Puts all accepted answers of the project into a new dataset, or into a draft. */
export function DatasetForm({ projectId, ready, onDone, onCancel }: Props) {
  const drafts = useRequest((signal) => loadDrafts(projectId, signal), [projectId]);
  const form = useForm<{ kind: RowKind; where: string; name: string }>({
    initial: { kind: 'chat', where: NEW, name: 'Better answers' },
    validate: ({ where, name }) => ({
      name: where === NEW && !name.trim() ? 'Give the dataset a name.' : null,
    }),
    onSubmit: async ({ kind, where, name }) =>
      onDone(
        await addToDataset({
          project_id: projectId,
          kind,
          name: where === NEW ? name.trim() : null,
          version_id: where === NEW ? null : where,
          line_id: null,
        }),
      ),
  });
  const { where } = form.values;
  return (
    <Form form={form} submitLabel="Put them into the dataset" onCancel={onCancel}>
      <p>
        {plural(ready, 'accepted answer is', 'accepted answers are')} in no dataset yet.
        Conversations that are for testing stay out.
      </p>
      <RadioField<RowKind>
        label="What a model learns from them"
        {...form.field('kind')}
        options={[
          {
            value: 'chat',
            label: 'To answer like the new answer',
            hint: 'One row for each request, with the better answer.',
          },
          {
            value: 'preference',
            label: 'To prefer the new answer to the first one',
            hint: 'A pair for each request. The model of the agent has to allow that.',
          },
        ]}
      />
      <SelectField
        label="Dataset"
        hint="Only a draft can take more rows."
        {...form.field('where')}
        options={[
          { value: NEW, label: 'A new dataset' },
          ...(drafts.status === 'ready' ? drafts.data : []).map((it) => ({
            value: it.id,
            label: `${it.dataset_name}, version ${it.number}`,
          })),
        ]}
      />
      {drafts.status === 'error' && (
        <ErrorState problem={drafts.problem} onRetry={drafts.reload} compact />
      )}
      {where === NEW && <TextField label="Name" maxLength={200} {...form.field('name')} />}
    </Form>
  );
}
