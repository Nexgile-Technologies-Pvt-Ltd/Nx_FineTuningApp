/** One GPU server: its key, its last check, its software and what the app keeps there (DSK-8). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  DataTable,
  EmptyState,
  ErrorState,
  formatBytes,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  Progress,
  SelectField,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { ServerForm } from './GpuServers';
import { freeOf, type GpuServer, SERVER_STATES, type ServerFile } from './words';

const POLL_MS = 1000;

export function GpuServerScreen({ params, query }: ScreenProps) {
  const serverId = params['serverId'] ?? '';
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/compute/servers/{server_id}', {
          params: { path: { server_id: serverId } },
          signal,
        }),
      ),
    [serverId],
  );
  const { reload } = state;
  const server = state.status === 'ready' ? state.data : null;
  const isInstalling = Boolean(server?.installing);
  useEffect(() => {
    if (!isInstalling) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [isInstalling, reload]);

  return (
    <div className="nx-stack">
      <PageHeader
        title={server?.name ?? 'GPU server'}
        trail={<Link to="/compute?tab=servers">GPU servers</Link>}
      >
        Runs on this server go on when the connection is lost, or when you close the app.
      </PageHeader>
      <Load state={state} loadingLabel="Loading the server">
        {(data) => (
          <Details server={data} onChanged={reload} checkNow={query.get('check') === '1'} />
        )}
      </Load>
    </div>
  );
}

interface PartProps {
  server: GpuServer;
  onChanged: () => void;
}

function useAct(onChanged: () => void) {
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const act = useCallback(
    async (name: string, work: () => Promise<unknown>, done?: string) => {
      setProblem(null);
      setBusy(name);
      try {
        await work();
        if (done) announce(done);
        return true;
      } catch (error) {
        setProblem(toProblem(error));
        return false;
      } finally {
        setBusy(null);
        onChanged();
      }
    },
    [onChanged],
  );
  return { act, problem, busy };
}

const path = (server: GpuServer) => ({ params: { path: { server_id: server.id } } });

function Details({ server, onChanged, checkNow }: PartProps & { checkNow: boolean }) {
  const { act, problem, busy } = useAct(onChanged);
  const [open, setOpen] = useState<'settings' | 'remove' | null>(null);
  const { tone, word } = SERVER_STATES[server.state];
  const check = useCallback(
    () =>
      act(
        'check',
        () => unwrap(engine.POST('/api/v1/compute/servers/{server_id}/check', path(server))),
        'The server was checked.',
      ),
    [act, server],
  );

  // After "Save and check", the first check starts by itself.
  const asked = useRef(false);
  useEffect(() => {
    if (!checkNow || asked.current || server.state !== 'not_checked') return;
    asked.current = true;
    void check();
  }, [check, checkNow, server.state]);

  return (
    <>
      <Card
        title="State"
        actions={
          <>
            <Button onClick={() => setOpen('settings')}>Change the settings</Button>{' '}
            <Button icon="refresh" busy={busy === 'check'} onClick={check}>
              Check now
            </Button>
          </>
        }
      >
        <div role="status">
          <StatusLabel tone={tone}>{word}</StatusLabel>{' '}
          {server.checked_at && `Last check: ${formatDateTime(server.checked_at)}.`}
          {busy === 'check' && ' Connecting. This takes up to a minute.'}
        </div>
        {server.problem && server.state !== 'key_changed' && (
          <Notice tone="warn" title={server.problem}>
            {server.next_step}
          </Notice>
        )}
        {problem && <ErrorState problem={problem} compact />}
        <KeyValueList
          items={[
            { label: 'Address', value: `${server.user}@${server.host}, port ${server.port}` },
            ...(server.jump_host
              ? [
                  {
                    label: 'Jump host',
                    value: `${server.jump_user}@${server.jump_host}, port ${server.jump_port}`,
                  },
                ]
              : []),
            { label: 'Sign in with', value: server.key_path ?? 'The SSH agent of this computer' },
            { label: 'Confirmed key', value: server.known_key ?? 'none yet' },
            { label: 'Folder on the server', value: server.folder },
            {
              label: 'After a run',
              value: server.removes_runs
                ? 'Its data and all its files are removed from the server'
                : 'Its data and files stay on the server',
            },
            { label: 'Runs that need it', value: server.runs.join(', ') || 'none' },
          ]}
        />
      </Card>
      {server.key_to_confirm && (
        <KeyQuestion
          server={server}
          onChanged={onChanged}
          key={server.key_to_confirm.fingerprint}
        />
      )}
      {server.check && <LastCheck server={server} onChanged={onChanged} />}
      {server.check && !server.key_to_confirm && (
        <>
          <Software server={server} onChanged={onChanged} />
          <Files server={server} onChanged={onChanged} />
        </>
      )}
      <div>
        <Button
          variant="danger"
          icon="trash"
          blockedReason={
            server.runs.length > 0
              ? `These runs still need it: ${server.runs.join(', ')}. Finish or cancel them first.`
              : null
          }
          onClick={() => setOpen('remove')}
        >
          Remove this server
        </Button>
      </div>
      {open === 'settings' && (
        <ServerForm
          server={server}
          onClose={() => setOpen(null)}
          onSaved={() => {
            setOpen(null);
            onChanged();
          }}
        />
      )}
      {open === 'remove' && <Removal server={server} onClose={() => setOpen(null)} />}
    </>
  );
}

function KeyQuestion({ server, onChanged }: PartProps) {
  const { act, problem, busy } = useAct(onChanged);
  const [asking, setAsking] = useState(false);
  const key = server.key_to_confirm;
  if (!key) return null;
  const isChange = server.state === 'key_changed';
  const where = key.is_jump_host ? `the jump host ${key.at}` : key.at;
  const confirm = () =>
    act(
      'confirm',
      () =>
        unwrap(
          engine.POST('/api/v1/compute/servers/{server_id}/confirm-key', {
            ...path(server),
            body: { fingerprint: key.fingerprint },
          }),
        ),
      'The key was confirmed.',
    );
  return (
    <Card title={isChange ? 'The key of the server has changed' : `Is this really ${where}?`}>
      {isChange ? (
        <Notice tone="bad" title={`The app refuses to connect to ${where}.`}>
          This happens when a server was installed again. It also happens when somebody else answers
          in its place, to read your data. Ask whoever runs the server before you go on.
        </Notice>
      ) : (
        <p>
          The app has not sent anything about you yet. Compare this fingerprint with the one that
          you got from whoever runs the server.
        </p>
      )}
      <KeyValueList
        items={[
          { label: 'Computer', value: where },
          { label: 'Kind of key', value: key.kind },
          { label: 'Fingerprint', value: <code>{key.fingerprint}</code> },
        ]}
      />
      <p>
        On the server itself, this command shows it:{' '}
        <code>ssh-keygen -lf /etc/ssh/ssh_host_{key.kind.toLowerCase().split('-')[0]}_key.pub</code>
      </p>
      {problem && <ErrorState problem={problem} compact />}
      <div>
        {isChange ? (
          <Button variant="danger" onClick={() => setAsking(true)}>
            Trust the new key
          </Button>
        ) : (
          <Button variant="primary" busy={busy === 'confirm'} onClick={confirm}>
            It is the same. Trust this key
          </Button>
        )}
      </div>
      <ConfirmDialog
        open={asking}
        danger
        title={`Trust the new key of ${where}?`}
        confirmLabel="I have asked. Trust the new key"
        onConfirm={async () => {
          await confirm();
        }}
        onClose={() => setAsking(false)}
      >
        From then on, the app sends your data to the computer with this key.
      </ConfirmDialog>
    </Card>
  );
}

const ANY = 'any';

function LastCheck({ server, onChanged }: PartProps) {
  const { act, problem, busy } = useAct(onChanged);
  if (!server.check) return null;
  const { machine, notes } = server.check;
  const nvidia = machine.gpus.filter((gpu) => gpu.vendor === 'nvidia');
  const choose = (gpu: string) =>
    act(
      'gpu',
      () =>
        unwrap(
          engine.PUT('/api/v1/compute/servers/{server_id}/gpu', {
            ...path(server),
            body: { gpu_id: gpu === ANY ? null : gpu },
          }),
        ),
      'The GPU was changed.',
    );
  return (
    <Card title="What the last check found">
      {notes.map((note) => (
        <Notice key={note} tone="warn" title={note} />
      ))}
      <DataTable
        label="GPUs"
        layout="fit"
        rows={machine.gpus}
        rowId={(gpu) => gpu.id}
        whenEmpty={<EmptyState title="No GPU was found" />}
        columns={[
          { id: 'name', header: 'GPU', cell: (gpu) => gpu.name, grow: 2 },
          {
            id: 'memory',
            header: 'Memory at the check',
            cell: (gpu) => freeOf(gpu.memory_free_bytes, gpu.memory_total_bytes),
            grow: 2,
          },
          { id: 'driver', header: 'Driver', cell: (gpu) => gpu.driver_version ?? 'unknown' },
          {
            id: 'train',
            header: 'Training',
            cell: (gpu) => (
              <StatusLabel tone={gpu.can_train ? 'good' : 'bad'}>
                {gpu.can_train ? 'Yes' : (gpu.problem ?? 'No')}
              </StatusLabel>
            ),
            grow: 2,
          },
        ]}
      />
      {nvidia.length > 1 && (
        <SelectField
          label="GPU for runs"
          hint="A run uses one GPU."
          value={server.gpu_id ?? ANY}
          disabled={busy === 'gpu'}
          onChange={choose}
          options={[
            { value: ANY, label: 'One that nobody uses' },
            ...nvidia.map((gpu, index) => ({ value: gpu.id, label: `${index + 1}: ${gpu.name}` })),
          ]}
        />
      )}
      {problem && <ErrorState problem={problem} compact />}
      <KeyValueList
        items={[
          { label: 'System', value: machine.os_version ?? 'Linux' },
          {
            label: 'Processor',
            value: `${machine.processor ?? machine.architecture ?? 'unknown'}, ${machine.cores ?? '?'} cores`,
          },
          { label: 'Memory', value: freeOf(machine.memory_free_bytes, machine.memory_total_bytes) },
          {
            label: 'Disk with the folder',
            value: freeOf(machine.disk_free_bytes, machine.disk_total_bytes, formatBytes),
          },
          { label: 'Containers', value: containersOf(server.check) },
        ]}
      />
    </Card>
  );
}

function containersOf(check: NonNullable<GpuServer['check']>): string {
  if (!check.container_program) return 'Not possible: no Docker or Podman. Runs do not need them.';
  const user = check.can_use_containers ? '' : ' It is not running, or this user may not use it.';
  const gpu = check.containers_with_gpu ? ' with GPU support' : ' without GPU support';
  return `${check.container_program}${gpu}.${user} Runs do not need it.`;
}

function Software({ server, onChanged }: PartProps) {
  const { act, problem, busy } = useAct(onChanged);
  const [asking, setAsking] = useState(false);
  const packs = server.check?.packs ?? [];
  const { installing, software_offered: offered } = server;
  const isThere = packs.some((pack) => pack.version === offered && !pack.damaged_files);
  const cancel = () =>
    act('cancel', () =>
      unwrap(engine.POST('/api/v1/compute/servers/{server_id}/software/cancel', path(server))),
    );
  return (
    <Card title="Training software">
      {packs.length === 0 && !installing && <p>It is not on the server yet. Runs need it.</p>}
      {packs.length > 0 && (
        <ul aria-label="Versions on the server">
          {packs.map((pack) => (
            <li key={pack.version}>
              Version {pack.version}, {formatBytes(pack.bytes)}.
              {pack.damaged_files > 0 &&
                ` ${pack.damaged_files} files are missing or changed. Install it again.`}
            </li>
          ))}
        </ul>
      )}
      {installing && (
        <>
          <Progress
            label={installing.step}
            value={installing.total_bytes ? installing.done_bytes / installing.total_bytes : null}
            {...(installing.total_bytes
              ? {
                  detail: `${formatBytes(installing.done_bytes)} of ${formatBytes(installing.total_bytes)}`,
                }
              : {})}
          />
          <div>
            <Button busy={busy === 'cancel'} onClick={cancel}>
              Cancel the installation
            </Button>
          </div>
        </>
      )}
      {server.install_problem && (
        <Notice tone="warn" title={server.install_problem}>
          {server.install_next_step}
        </Notice>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {offered && !isThere && !installing && (
        <div>
          <Button variant="primary" icon="download" onClick={() => setAsking(true)}>
            Install version {offered}
          </Button>
        </div>
      )}
      <ConfirmDialog
        open={asking}
        title={`Install the training software on ${server.name}?`}
        confirmLabel="Allow and install"
        onConfirm={async () => {
          await act(
            'install',
            () => unwrap(engine.POST('/api/v1/compute/servers/{server_id}/software', path(server))),
            'The installation has started.',
          );
        }}
        onClose={() => setAsking(false)}
      >
        <KeyValueList
          items={[
            { label: 'Version', value: offered },
            { label: 'To load', value: formatBytes(server.download_bytes) },
            { label: 'Comes from', value: server.software_hosts?.join(', ') },
          ]}
        />
        <p>
          This computer loads the software from its publishers, checks every file against a signed
          list, and sends it to the server. The server needs no internet. Only the folder of the app
          changes there.
        </p>
        <p>
          Parts of it belong to NVIDIA and come under its own licence. By installing the software
          you accept it. Read it here: https://docs.nvidia.com/cuda/eula/
        </p>
      </ConfirmDialog>
    </Card>
  );
}

const KINDS: Record<string, string> = {
  software: 'Training software',
  model: 'Base model',
  run: 'Run with its data',
};

function Files({ server, onChanged }: PartProps) {
  const { act, problem, busy } = useAct(onChanged);
  const [files, setFiles] = useState<ServerFile[] | null>(null);
  const [removing, setRemoving] = useState<ServerFile | null>(null);
  const list = () =>
    act('list', async () => {
      const found = await unwrap(
        engine.GET('/api/v1/compute/servers/{server_id}/files', path(server)),
      );
      setFiles(found.items);
    });
  const remove = (file: ServerFile) =>
    act(
      'remove',
      async () => {
        const left = await unwrap(
          engine.POST('/api/v1/compute/servers/{server_id}/files/remove', {
            ...path(server),
            body: { path: file.path },
          }),
        );
        setFiles(left.items);
      },
      `${file.name} was removed from the server.`,
    );
  const runs = files?.filter((file) => file.kind === 'run').length ?? 0;
  return (
    <Card
      title="Files of the app on the server"
      actions={
        <Button icon="refresh" busy={busy === 'list'} onClick={list}>
          {files ? 'List again' : 'List them now'}
        </Button>
      }
    >
      {files === null && (
        <p>The app asks the server for each list, so you see what is really there.</p>
      )}
      {files && (
        <>
          <Notice
            tone={runs ? 'info' : 'good'}
            title={
              runs
                ? `Data of ${runs === 1 ? 'one run is' : `${runs} runs is`} on the server.`
                : 'No data of a run is on the server.'
            }
          />
          <DataTable
            label="Files on the server"
            layout="fit"
            rows={files}
            rowId={(file) => file.path}
            whenEmpty={<EmptyState title="Nothing of the app is on the server" />}
            columns={[
              { id: 'kind', header: 'What', cell: (file) => KINDS[file.kind] ?? file.kind },
              { id: 'path', header: 'Folder', cell: (file) => file.path, grow: 2 },
              { id: 'size', header: 'Size', cell: (file) => formatBytes(file.bytes) },
              {
                id: 'remove',
                header: 'Remove',
                cell: (file) => (
                  <Button
                    size="small"
                    icon="trash"
                    aria-label={`Remove ${file.path}`}
                    blockedReason={file.in_use ? 'A run that has not ended needs it.' : null}
                    onClick={() => setRemoving(file)}
                  >
                    Remove
                  </Button>
                ),
              },
            ]}
          />
        </>
      )}
      {problem && <ErrorState problem={problem} compact />}
      <ConfirmDialog
        open={removing !== null}
        danger
        title={`Remove ${removing?.path ?? ''} from ${server.name}?`}
        confirmLabel="Remove from the server"
        onConfirm={async () => {
          if (removing) await remove(removing);
        }}
        onClose={() => setRemoving(null)}
      >
        {removing?.kind === 'run'
          ? 'What the app has not brought back yet is lost.'
          : 'The next run sends it again, which takes time.'}
      </ConfirmDialog>
    </Card>
  );
}

function Removal({ server, onClose }: { server: GpuServer; onClose: () => void }) {
  const [alsoThere, setAlsoThere] = useState(true);
  const [anyway, setAnyway] = useState(false);
  const navigate = useNavigate();
  return (
    <ConfirmDialog
      open
      danger
      title={`Remove ${server.name}?`}
      confirmLabel="Remove the server"
      onConfirm={async () => {
        await unwrap(
          engine.DELETE('/api/v1/compute/servers/{server_id}', {
            params: {
              path: { server_id: server.id },
              query: { also_there: alsoThere, anyway: !alsoThere && anyway },
            },
          }),
        );
        announce(`${server.name} was removed.`);
        navigate('/compute?tab=servers');
      }}
      onClose={onClose}
    >
      <p>The app forgets its address, its key and its settings. Your runs and results stay here.</p>
      <CheckboxField
        label="First delete everything of the app from the server"
        hint="The training software, the base models, and files of runs that are left. The server has to be on."
        checked={alsoThere}
        onChange={setAlsoThere}
      />
      {!alsoThere && (
        <CheckboxField
          label="Also when files of ended runs are still there"
          hint="Then nobody removes them but you."
          checked={anyway}
          onChange={setAnyway}
        />
      )}
    </ConfirmDialog>
  );
}
