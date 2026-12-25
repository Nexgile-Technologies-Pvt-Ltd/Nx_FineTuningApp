import { unwrap } from '@nexgile/api-client';
import { Form, RadioField, TextField, useForm } from '@nexgile/ui';
import { engine } from '../../../app/engine';
import { FolderChoice, useFolderCheck } from './FolderChoice';
import { canChooseFolders, placeOf, type Workspace } from './requests';

type Place = 'usual' | 'chosen';

/** The name of a new workspace, and where its files go. */
export function NewWorkspaceForm(props: {
  /** Suggested as the name. */
  name?: string;
  submitLabel: string;
  onCreated: (workspace: Workspace) => void | Promise<void>;
  onCancel?: () => void;
}) {
  const { onCreated, onCancel, submitLabel } = props;
  const form = useForm<{ name: string; place: Place }>({
    initial: { name: props.name ?? '', place: 'usual' },
    validate: (values) => ({ name: values.name.trim() ? null : 'Enter a name.' }),
    onSubmit: async ({ name, place }) => {
      const chosen = place === 'chosen' ? check.folder : null;
      await onCreated(
        await unwrap(
          engine.POST('/api/v1/core/workspaces', {
            body: { name: name.trim(), folder: chosen && placeOf(chosen, name) },
          }),
        ),
      );
      if (chosen) await window.nx?.files?.release([chosen.id]);
    },
  });
  const check = useFolderCheck(form.values.name);
  const { place } = form.values;
  return (
    <Form
      form={form}
      submitLabel={submitLabel}
      blockedReason={place === 'chosen' ? check.blocked : null}
      {...(onCancel && { onCancel })}
    >
      <TextField
        label="Name"
        hint="For example the name of your company or department. You can change it later."
        maxLength={100}
        autoComplete="off"
        {...form.field('name')}
      />
      {canChooseFolders() && (
        <RadioField<Place>
          label="Where to keep the files"
          options={[
            {
              value: 'usual',
              label: 'In the folder of the app',
              hint: 'On this computer, in your own user folder. Choose this if you are not sure.',
            },
            {
              value: 'chosen',
              label: 'In a folder that you choose',
              hint: 'For example on a larger disk. It must not be a network drive, or a folder that OneDrive, iCloud or another program keeps in sync.',
            },
          ]}
          {...form.field('place')}
        />
      )}
      {place === 'chosen' && <FolderChoice check={check} title="Where should the workspace go?" />}
    </Form>
  );
}
