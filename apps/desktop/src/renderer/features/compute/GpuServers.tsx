/** The user's own Linux computers with GPUs, reached over SSH (DSK-8). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  NumberField,
  parseNumber,
  RadioField,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import type { FileHandle } from '../../../preload/contract';
import { engine } from '../../app/engine';
import { gpusOf, type GpuServer, SERVER_STATES } from './words';

export function GpuServers() {
  const [adding, setAdding] = useState(false);
  const navigate = useNavigate();
  const servers = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/compute/servers', { signal })),
    [],
  );
  const add = (
    <Button variant="primary" icon="add" onClick={() => setAdding(true)}>
      Add a GPU server
    </Button>
  );
  return (
    <div className="nx-stack">
      <p>
        A Linux computer with an NVIDIA GPU that you reach over SSH. Runs there use the same
        settings and the same screens as runs on this computer.
      </p>
      <Load
        state={servers}
        loadingLabel="Loading the GPU servers"
        isEmpty={({ items }) => items.length === 0}
        whenEmpty={
          <EmptyState title="No GPU servers yet" action={add}>
            Add one when this computer has no GPU, or one that is too small. You need its address, a
            user name and an SSH key.
          </EmptyState>
        }
      >
        {({ items }) => (
          <>
            <div>{add}</div>
            {items.map((server) => (
              <ServerCard key={server.id} server={server} />
            ))}
          </>
        )}
      </Load>
      {adding && (
        <ServerForm
          onClose={() => setAdding(false)}
          onSaved={(server) => navigate(`/compute/servers/${server.id}?check=1`)}
        />
      )}
    </div>
  );
}

function ServerCard({ server }: { server: GpuServer }) {
  const { tone, word } = SERVER_STATES[server.state];
  return (
    <Card title={server.name} actions={<StatusLabel tone={tone}>{word}</StatusLabel>}>
      <KeyValueList
        items={[
          { label: 'Address', value: `${server.user}@${server.host}` },
          { label: 'GPU', value: gpusOf(server) },
          {
            label: 'Last check',
            value: server.checked_at ? formatDateTime(server.checked_at) : 'never',
          },
          ...(server.problem ? [{ label: 'Problem', value: server.problem }] : []),
        ]}
      />
      <p>
        <Link to={`/compute/servers/${server.id}`}>Open {server.name}</Link>
      </p>
    </Card>
  );
}

const USUAL_FOLDER = '~/.nx-finetuning';

interface FormProps {
  /** Filled in when its settings are changed. */
  server?: GpuServer;
  onClose: () => void;
  onSaved: (server: GpuServer) => void;
}

export function ServerForm({ server, onClose, onSaved }: FormProps) {
  const [file, setFile] = useState<FileHandle | null>(null);
  const form = useForm({
    initial: {
      name: server?.name ?? '',
      host: server?.host ?? '',
      port: String(server?.port ?? 22),
      user: server?.user ?? '',
      signIn: (server && !server.key_path ? 'agent' : 'file') as 'file' | 'agent',
      keyPath: server?.key_path ?? '',
      password: '',
      sessionOnly: false,
      hasJump: Boolean(server?.jump_host),
      jumpHost: server?.jump_host ?? '',
      jumpPort: String(server?.jump_port ?? 22),
      jumpUser: server?.jump_user ?? '',
      folder: server?.folder ?? USUAL_FOLDER,
      removes: server?.removes_runs ?? true,
    },
    validate: (it) => ({
      name: it.name.trim() ? null : 'Enter a name for the lists.',
      host: it.host.trim() ? null : 'Enter the name or the IP address of the server.',
      port: isPort(it.port) ? null : 'Enter a number from 1 to 65535. The usual one is 22.',
      user: it.user.trim() ? null : 'Enter the user name on the server.',
      keyPath:
        it.signIn === 'agent' || file || it.keyPath.trim()
          ? null
          : 'Choose the file with your private key.',
      jumpHost: !it.hasJump || it.jumpHost.trim() ? null : 'Enter the address of the jump host.',
      jumpPort: !it.hasJump || isPort(it.jumpPort) ? null : 'Enter a number from 1 to 65535.',
      folder: /^(~\/|\/)./.test(it.folder.trim())
        ? null
        : 'Enter a folder that begins with “/” or “~/”.',
    }),
    onSubmit: async (it) => {
      const usesFile = it.signIn === 'file';
      const body = {
        name: it.name.trim(),
        host: it.host.trim(),
        port: Number(it.port),
        user: it.user.trim(),
        key_path: usesFile ? (file ? pathOf(file) : it.keyPath.trim()) : null,
        key_password: usesFile && it.password ? it.password : null,
        session_only: it.sessionOnly,
        jump_host: it.hasJump ? it.jumpHost.trim() : null,
        jump_port: it.hasJump ? Number(it.jumpPort) : null,
        jump_user: it.hasJump && it.jumpUser.trim() ? it.jumpUser.trim() : null,
        folder: it.folder.trim(),
        removes_runs: it.removes,
      };
      const saved = await unwrap(
        server
          ? engine.PUT('/api/v1/compute/servers/{server_id}', {
              params: { path: { server_id: server.id } },
              body,
            })
          : engine.POST('/api/v1/compute/servers', { body }),
      );
      if (file) await window.nx?.files?.release([file.id]);
      announce(`${saved.name} was saved.`);
      onSaved(saved);
    },
  });
  const { signIn, hasJump, password } = form.values;

  async function choose() {
    const [chosen] =
      (await window.nx?.files?.choose({ kind: 'file', title: 'Choose your private SSH key' })) ??
      [];
    if (!chosen) return;
    setFile(chosen);
    form.set('keyPath', chosen.name);
  }

  return (
    <Dialog
      open
      size="large"
      title={server ? `Settings of ${server.name}` : 'Add a GPU server'}
      onClose={onClose}
    >
      <Form
        form={form}
        submitLabel={server ? 'Save the settings' : 'Save and check'}
        onCancel={onClose}
      >
        <TextField label="Name" hint="As you want to see it in lists." {...form.field('name')} />
        <TextField
          label="Address"
          hint="The name or the IP address of the server."
          autoComplete="off"
          spellCheck={false}
          {...form.field('host')}
        />
        <NumberField label="Port" {...form.field('port')} />
        <TextField
          label="User name"
          autoComplete="off"
          spellCheck={false}
          {...form.field('user')}
        />
        <RadioField
          label="Sign in with"
          options={[
            {
              value: 'file',
              label: 'A key file',
              hint: 'The app reads the file at each connection and keeps no copy of it.',
            },
            {
              value: 'agent',
              label: 'The SSH agent of this computer',
              hint: 'For keys that are loaded there already, also on a security key.',
            },
          ]}
          {...form.field('signIn')}
        />
        {signIn === 'file' && (
          <>
            <TextField
              label="Private key"
              hint="For example ~/.ssh/id_ed25519"
              autoComplete="off"
              spellCheck={false}
              {...form.field('keyPath')}
              onChange={(value) => {
                setFile(null);
                form.set('keyPath', value);
              }}
            />
            {window.nx?.files && (
              <div>
                <Button icon="folder" onClick={choose}>
                  Choose the key file
                </Button>
              </div>
            )}
            <TextField
              label="Password of the key"
              type="password"
              optional
              hint={
                server?.has_password
                  ? 'One is saved. Leave this empty to keep it.'
                  : 'Only when the key has one. It goes into the secret store of this computer.'
              }
              autoComplete="off"
              {...form.field('password')}
            />
            {password && (
              <CheckboxField
                label="Keep the password only until the app closes"
                {...form.check('sessionOnly')}
              />
            )}
          </>
        )}
        <CheckboxField
          label="Go through a jump host"
          hint="When the server can be reached only from another computer."
          {...form.check('hasJump')}
        />
        {hasJump && (
          <>
            <TextField
              label="Address of the jump host"
              autoComplete="off"
              spellCheck={false}
              {...form.field('jumpHost')}
            />
            <NumberField label="Port of the jump host" {...form.field('jumpPort')} />
            <TextField
              label="User name on the jump host"
              optional
              hint="Empty means the same as on the server."
              autoComplete="off"
              spellCheck={false}
              {...form.field('jumpUser')}
            />
          </>
        )}
        <CheckboxField
          label="Remove the data and all files of a run from the server when it has ended"
          hint="The result is brought back first. The base model and the training software stay for the next run."
          {...form.check('removes')}
        />
        <TextField
          label="Folder on the server"
          hint="The app keeps its files only below this folder. Choose one on a large disk."
          autoComplete="off"
          spellCheck={false}
          {...form.field('folder')}
        />
      </Form>
    </Dialog>
  );
}

/** The window does not know the path, so the main process puts it into the request. */
const pathOf = (file: FileHandle) => ({ $handle: file.id }) as unknown as string;

function isPort(text: string): boolean {
  const port = parseNumber(text);
  return port !== null && Number.isInteger(port) && port >= 1 && port <= 65535;
}
