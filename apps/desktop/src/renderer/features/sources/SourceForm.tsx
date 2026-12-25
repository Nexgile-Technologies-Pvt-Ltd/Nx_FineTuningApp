import { type Schemas, unwrap } from '@nexgile/api-client';
import { Button, CheckboxField, Form, TextField, useForm } from '@nexgile/ui';
import { useState } from 'react';
import type { FileHandle } from '../../../preload/contract';
import { engine } from '../../app/engine';
import { AudienceFields } from './AudienceFields';
import { chosenLanguages, LanguageFields, languageValues } from './Languages';
import { changeSource } from './requests';
import { audienceProblems, audienceValues, toSharing } from './sharing';
import { folderChooser, releaseChosen } from './upload';

type Source = Schemas['SourceInfo'];

/** Connect a folder, or change one that is connected. */
export function FolderForm(props: {
  projectId: string;
  source?: Source;
  onSaved: (sourceId: string) => void;
  onCancel: () => void;
}) {
  const { source } = props;
  const choose = folderChooser();
  // The window only gets the name of a chosen folder. The main process puts in the whole path.
  const [chosen, setChosen] = useState<FileHandle | null>(null);
  const form = useForm({
    initial: {
      name: source?.name ?? '',
      folder: String(source?.settings['folder'] ?? ''),
      download: source?.settings['download_online_files'] === true,
      ...languageValues(source),
      ...audienceValues(),
    },
    validate: (values) => ({
      ...(source ? {} : audienceProblems(values)),
      name: values.name.trim() ? null : 'Enter a name, for example “Claims 2026”.',
      folder: values.folder.trim() ? null : 'Enter the path of the folder.',
    }),
    onSubmit: async (values) => {
      const settings = {
        folder: chosen ? { $handle: chosen.id } : values.folder.trim(),
        download_online_files: values.download,
      };
      const reading = { languages: chosenLanguages(values) };
      const name = values.name.trim();
      const saved = source
        ? await changeSource(source.id, { name, settings, reading })
        : await unwrap(
            engine.POST('/api/v1/sources/connections', {
              body: {
                project_id: props.projectId,
                name,
                kind: 'local_folder',
                settings,
                // Chosen on the next screen, which shows what is there.
                rules: { include: [], exclude: [], media_types: [] },
                reading,
                session_only: false,
                allow_addresses: [],
                sharing: toSharing(values),
              },
            }),
          );
      void releaseChosen(chosen);
      props.onSaved(saved.id);
    },
  });

  async function chooseFolder() {
    const handle = await choose?.();
    if (!handle) return;
    setChosen(handle);
    form.set('folder', handle.name);
    if (!form.values.name.trim()) form.set('name', handle.name);
  }

  return (
    <Form
      form={form}
      submitLabel={source ? 'Save changes' : 'Connect and look'}
      onCancel={props.onCancel}
    >
      <TextField
        label="Folder"
        hint={
          chosen
            ? 'The folder that you chose. The app only reads. It never changes or deletes a file there.'
            : 'The full path, for example C:\\Claims or /home/you/claims. The app only reads. It never changes or deletes a file there.'
        }
        spellCheck={false}
        {...form.field('folder')}
        onChange={(value) => {
          setChosen(null);
          form.set('folder', value);
        }}
      />
      {choose && (
        <div>
          <Button icon="folder" onClick={() => void chooseFolder()}>
            Choose a folder
          </Button>
        </div>
      )}
      <TextField label="Name" {...form.field('name')} maxLength={200} />
      <CheckboxField
        label="Download files that are only in OneDrive or iCloud"
        hint="Without this, the app leaves them out and tells you how many there are. Downloads use disk space and your connection."
        {...form.check('download')}
      />
      {!source && <AudienceFields values={form.values} set={form.set} errors={form.errors} />}
      <LanguageFields values={form.values} set={form.set} />
    </Form>
  );
}
