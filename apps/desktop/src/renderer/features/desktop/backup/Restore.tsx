/** From a backup file to a new workspace: the password, a look at what is in it, and the place. */
import {
  Button,
  Dialog,
  ErrorState,
  Form,
  formatBytes,
  formatDateTime,
  RadioField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import type { BackupContent, FileHandle } from '../../../../preload/contract';
import { FolderChoice, useFolderCheck } from '../workspaces/FolderChoice';
import { type Backups, backups, FILTERS, useBackups } from './backups';
import { ModelList } from './ModelList';
import { Work } from './Work';

/** `onRestored`: the app has another workspace open now. */
export function RestoreButton({ onRestored }: { onRestored: () => void }) {
  const state = useBackups();
  const bridge = backups();
  const [open, setOpen] = useState(false);
  // Stays when the password was wrong.
  const [file, setFile] = useState<FileHandle | null>(null);
  const restored = state?.restored ?? null;
  const started = state?.work?.step;
  useEffect(() => {
    if (restored) onRestored();
  }, [restored, onRestored]);
  // Also when the window was closed or loaded again in the middle.
  const goesOn = started === 'restoring' || started === 'opening';
  if (!state || !bridge) return null;
  const { work, checked, problem } = state;
  const close = () => {
    setOpen(false);
    if (work) void bridge.cancel();
    void bridge.forget();
  };
  return (
    <>
      <Button
        blockedReason={work && !goesOn ? 'Wait until the backup is done.' : null}
        onClick={() => {
          void bridge.forget();
          setFile(null);
          setOpen(true);
        }}
      >
        Restore a backup
      </Button>
      <Dialog open={open || goesOn} title="Restore a backup" onClose={close}>
        <div className="nx-stack">
          {problem && !work && <ErrorState problem={problem} compact />}
          {work ? (
            <Work work={work} />
          ) : checked ? (
            <PlaceForm content={checked} bridge={bridge} onCancel={close} />
          ) : (
            <OpenForm bridge={bridge} file={file} onFile={setFile} onCancel={close} />
          )}
        </div>
      </Dialog>
    </>
  );
}

function OpenForm(props: {
  bridge: Backups;
  file: FileHandle | null;
  onFile: (file: FileHandle) => void;
  onCancel: () => void;
}) {
  const { bridge, file, onFile, onCancel } = props;
  const form = useForm({
    initial: { password: '' },
    validate: ({ password }) => ({
      password: password ? null : 'Enter the password of this backup.',
    }),
    onSubmit: async ({ password }) => {
      if (file) await bridge.check(file.id, password);
    },
  });
  const choose = async () => {
    const [chosen] =
      (await window.nx?.files?.choose({
        kind: 'file',
        title: 'Choose the backup',
        filters: FILTERS,
      })) ?? [];
    if (chosen) onFile(chosen);
  };
  return (
    <Form
      form={form}
      submitLabel="Check the backup"
      onCancel={onCancel}
      blockedReason={file ? null : 'Choose the file first.'}
    >
      <p>
        The app first reads the whole file and checks it. Then it makes a new workspace from it. The
        workspaces that you have stay as they are.
      </p>
      <div className="nx-row">
        <Button icon="archive" onClick={() => void choose()}>
          {file ? 'Choose another file' : 'Choose the file'}
        </Button>
        {file && (
          <span dir="auto">
            {file.name}
            {file.size !== undefined && ` (${formatBytes(file.size)})`}
          </span>
        )}
      </div>
      <TextField
        label="Password of the backup"
        type="password"
        autoComplete="off"
        hint="Without it nobody can open the backup, not even we."
        {...form.field('password')}
      />
    </Form>
  );
}

type Place = 'usual' | 'chosen';

function PlaceForm(props: { content: BackupContent; bridge: Backups; onCancel: () => void }) {
  const { content, bridge, onCancel } = props;
  const check = useFolderCheck(content.name);
  const form = useForm<{ place: Place }>({
    initial: { place: 'usual' },
    onSubmit: async ({ place }) => {
      const folder = place === 'chosen' ? check.folder : null;
      await bridge.restore(folder && { handle: folder.id, child: content.name });
    },
  });
  const { place } = form.values;
  return (
    <Form
      form={form}
      submitLabel="Restore as a new workspace"
      onCancel={onCancel}
      blockedReason={place === 'chosen' ? check.blocked : null}
    >
      <p>
        The backup is complete. It holds the workspace “<span dir="auto">{content.name}</span>” as
        it was on {formatDateTime(content.madeAt)}, with {formatBytes(content.bytes)}. Version{' '}
        {content.app} of the app made it.
      </p>
      {content.leftOut.length > 0 && (
        <div>
          <p>These base models are not in it:</p>
          <ModelList models={content.leftOut} />
        </div>
      )}
      <RadioField<Place>
        label="Where to keep the files"
        options={[
          {
            value: 'usual',
            label: 'In the folder of the app',
            hint: 'On this computer, in your own user folder. Choose this if you are not sure.',
          },
          { value: 'chosen', label: 'In a folder that you choose' },
        ]}
        {...form.field('place')}
      />
      {place === 'chosen' && <FolderChoice check={check} title="Where should the workspace go?" />}
    </Form>
  );
}
