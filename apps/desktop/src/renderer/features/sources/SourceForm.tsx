import { type Schemas, unwrap } from '@nexgile/api-client';
import { CheckboxField, Form, TextAreaField, TextField, useForm } from '@nexgile/ui';
import { engine } from '../../app/engine';
import { chosenLanguages, LanguageFields, languageValues } from './Languages';
import { changeSource } from './requests';

type Source = Schemas['SourceInfo'];

function lines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
}

/** Connect a folder, or change one that is connected. */
export function FolderForm(props: {
  projectId: string;
  source?: Source;
  onSaved: (sourceId: string) => void;
  onCancel: () => void;
}) {
  const { source } = props;
  const form = useForm({
    initial: {
      name: source?.name ?? '',
      folder: String(source?.settings['folder'] ?? ''),
      download: source?.settings['download_online_files'] === true,
      include: source?.rules.include?.join('\n') ?? '',
      exclude: source?.rules.exclude?.join('\n') ?? '',
      ...languageValues(source),
    },
    validate: (values) => ({
      name: values.name.trim() ? null : 'Enter a name, for example “Claims 2026”.',
      folder: values.folder.trim() ? null : 'Enter the path of the folder.',
    }),
    onSubmit: async (values) => {
      const settings = { folder: values.folder.trim(), download_online_files: values.download };
      const rules = {
        include: lines(values.include),
        exclude: lines(values.exclude),
        media_types: source?.rules.media_types ?? [],
      };
      const reading = { languages: chosenLanguages(values) };
      const name = values.name.trim();
      const saved = source
        ? await changeSource(source.id, { name, settings, rules, reading })
        : await unwrap(
            engine.POST('/api/v1/sources/connections', {
              body: {
                project_id: props.projectId,
                name,
                kind: 'local_folder',
                settings,
                rules,
                reading,
                session_only: false,
              },
            }),
          );
      props.onSaved(saved.id);
    },
  });
  return (
    <Form
      form={form}
      submitLabel={source ? 'Save changes' : 'Connect folder'}
      onCancel={props.onCancel}
    >
      <TextField label="Name" {...form.field('name')} maxLength={200} />
      <TextField
        label="Folder"
        hint="The full path, for example C:\Claims or /home/you/claims. The app only reads. It never changes or deletes a file there."
        spellCheck={false}
        {...form.field('folder')}
      />
      <CheckboxField
        label="Download files that are only in OneDrive or iCloud"
        hint="Without this, the app leaves them out and tells you how many there are. Downloads use disk space and your connection."
        {...form.check('download')}
      />
      <TextAreaField
        label="Read only these files"
        hint="One pattern on each line, for example *.pdf or Contracts/**. Leave it empty to read everything."
        optional
        rows={3}
        spellCheck={false}
        {...form.field('include')}
      />
      <TextAreaField
        label="Leave these files out"
        hint="One pattern on each line, for example drafts/** or *.tmp."
        optional
        rows={3}
        spellCheck={false}
        {...form.field('exclude')}
      />
      <LanguageFields values={form.values} set={form.set} />
    </Form>
  );
}
