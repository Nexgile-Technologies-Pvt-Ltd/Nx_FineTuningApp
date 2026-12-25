/** Add-on packs: large software that is loaded only when somebody needs it (DSK-6). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  ErrorState,
  Form,
  formatBytes,
  KeyValueList,
  Load,
  Notice,
  type Problem,
  Progress,
  Dialog,
  StatusLabel,
  TextField,
  type Tone,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import type { FileHandle } from '../../../preload/contract';
import { engine } from '../../app/engine';
import type { Pack, PackKind } from './words';

const ABOUT: Record<PackKind, string> = {
  trainer: 'PyTorch and the training worker. Needed to train on the NVIDIA GPU of this computer.',
  trainer_mlx: 'MLX and the training worker. Needed to train on this Mac.',
  model_server: 'Runs models on this computer, for test chat and for tests of a trained model.',
  gpu_server:
    'Runs models with vLLM on a Linux computer with an NVIDIA GPU, for many requests at once.',
  documents: 'Reads text, tables and scans from documents.',
};

const STATES: Record<Pack['state'], { tone: Tone; word: string }> = {
  ready: { tone: 'good', word: 'Ready' },
  installing: { tone: 'info', word: 'Installing' },
  damaged: { tone: 'warn', word: 'Damaged' },
  not_installed: { tone: 'quiet', word: 'Not installed' },
  not_available: { tone: 'quiet', word: 'Not for this computer' },
};

const POLL_MS = 1000;

export function Packs() {
  const packs = useRequest((signal) => unwrap(engine.GET('/api/v1/compute/packs', { signal })), []);
  const installing =
    packs.status === 'ready' && packs.data.items.some((pack) => pack.state === 'installing');
  const reload = packs.status === 'loading' ? undefined : packs.reload;

  useEffect(() => {
    if (!installing || !reload) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [installing, reload]);

  return (
    <Load state={packs} loadingLabel="Looking for add-on packs">
      {({ items }) => (
        <>
          {items
            .filter((pack) => pack.state !== 'not_available')
            .map((pack) => (
              <PackCard key={pack.kind} pack={pack} onChanged={() => reload?.()} />
            ))}
          <Unavailable packs={items.filter((pack) => pack.state === 'not_available')} />
        </>
      )}
    </Load>
  );
}

function Unavailable({ packs }: { packs: readonly Pack[] }) {
  if (packs.length === 0) return null;
  return (
    <Card title="Not for this computer">
      <KeyValueList
        items={packs.map((pack) => ({
          label: pack.name,
          value: `${pack.reason ?? ''} ${pack.next_step ?? ''}`,
        }))}
      />
    </Card>
  );
}

/** Parts that are not open source. Their owners ask everybody who uses them to accept their terms. */
const OWNERS = [
  { owner: 'NVIDIA', terms: 'https://docs.nvidia.com/cuda/eula/' },
  {
    owner: 'Microsoft',
    terms: 'https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution',
  },
];

function ownersOf(pack: Pack) {
  return OWNERS.filter(({ owner }) =>
    pack.licences.some((licence) => licence.includes(owner) && /proprietary/i.test(licence)),
  );
}

type Question =
  { ask: 'install' } | { ask: 'file' } | { ask: 'save' } | { ask: 'remove'; version: string };

function PackCard({ pack, onChanged }: { pack: Pack; onChanged: () => void }) {
  const [question, setQuestion] = useState<Question | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const { tone, word } = STATES[pack.state];
  const versions = pack.versions ?? [];
  const isNew = pack.newest_version && !versions.some((it) => it.version === pack.newest_version);

  async function act(work: () => Promise<unknown>, done: string) {
    setProblem(null);
    setBusy(true);
    try {
      await work();
      announce(done);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
      setQuestion(null);
      onChanged();
    }
  }

  const path = { kind: pack.kind };
  const install = () =>
    act(
      () => unwrap(engine.POST('/api/v1/compute/packs/{kind}/install', { params: { path } })),
      `${pack.name}: the installation has started.`,
    );
  const cancel = () =>
    act(
      () => unwrap(engine.POST('/api/v1/compute/packs/{kind}/cancel', { params: { path } })),
      `${pack.name}: the installation is being cancelled.`,
    );
  const repair = (version: string) =>
    act(
      () =>
        unwrap(
          engine.POST('/api/v1/compute/packs/{kind}/versions/{version}/repair', {
            params: { path: { ...path, version } },
          }),
        ),
      `${pack.name}: the repair has started.`,
    );
  const remove = (version: string) =>
    act(
      () =>
        unwrap(
          engine.DELETE('/api/v1/compute/packs/{kind}/versions/{version}', {
            params: { path: { ...path, version } },
          }),
        ),
      `${pack.name} ${version} was removed.`,
    );

  return (
    <Card title={pack.name} actions={<StatusLabel tone={tone}>{word}</StatusLabel>}>
      <p>{ABOUT[pack.kind]}</p>
      {pack.state === 'installing' && pack.progress && (
        <>
          <Progress
            label={pack.progress.step}
            value={
              pack.progress.total_bytes
                ? pack.progress.done_bytes / pack.progress.total_bytes
                : null
            }
            {...(pack.progress.total_bytes
              ? {
                  detail: `${formatBytes(pack.progress.done_bytes)} of ${formatBytes(pack.progress.total_bytes)}`,
                }
              : {})}
          />
          <Button busy={busy} onClick={cancel}>
            Cancel the installation
          </Button>
        </>
      )}
      {pack.reason && (
        <Notice tone="warn" title={pack.reason}>
          {pack.next_step}
        </Notice>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {versions.length > 0 && (
        <ul aria-label={`Installed versions of ${pack.name}`}>
          {versions.map((it) => (
            <li key={it.version}>
              Version {it.version}, {formatBytes(it.bytes)} on the disk.{' '}
              {it.damaged_files ? (
                <Button size="small" busy={busy} onClick={() => repair(it.version)}>
                  Repair version {it.version}
                </Button>
              ) : null}{' '}
              <Button
                size="small"
                icon="trash"
                blockedReason={
                  it.used_by?.length
                    ? `These runs still need it: ${it.used_by.join(', ')}. Finish or cancel them first.`
                    : null
                }
                onClick={() => setQuestion({ ask: 'remove', version: it.version })}
              >
                Remove version {it.version}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {pack.state !== 'installing' && (
        <p>
          {isNew && (
            <Button
              variant={versions.length ? 'secondary' : 'primary'}
              icon="download"
              onClick={() => setQuestion({ ask: 'install' })}
            >
              {versions.length ? `Update to ${pack.newest_version}` : 'Install'}
            </Button>
          )}{' '}
          <Button icon="folder" onClick={() => setQuestion({ ask: 'file' })}>
            Install from a file
          </Button>{' '}
          {pack.newest_version && (
            <Button icon="download" onClick={() => setQuestion({ ask: 'save' })}>
              Save as a file
            </Button>
          )}
        </p>
      )}

      <ConfirmDialog
        open={question?.ask === 'install'}
        title={`Install “${pack.name}”?`}
        confirmLabel="Allow and install"
        onConfirm={install}
        onClose={() => setQuestion(null)}
      >
        <KeyValueList
          items={[
            { label: 'Version', value: pack.newest_version },
            { label: 'To load', value: formatBytes(pack.download_bytes) },
            {
              label: 'On the disk',
              value: versions.length
                ? 'The old version stays until you remove it'
                : formatBytes(pack.installed_bytes),
            },
            { label: 'Comes from', value: pack.hosts?.join(', ') },
          ]}
        />
        <p>
          The app may then connect to these addresses to load add-on packs. It checks every file
          against a signed list. Your own Python and GPU software stay as they are.
        </p>
        {ownersOf(pack).map(({ owner, terms }) => (
          <p key={owner}>
            Parts of this pack belong to {owner} and come under its own licence. By installing the
            pack you accept it. Read it here: {terms}
          </p>
        ))}
      </ConfirmDialog>
      {(question?.ask === 'file' || question?.ask === 'save') && (
        <FileQuestion
          pack={pack}
          ask={question.ask}
          onClose={() => setQuestion(null)}
          onStarted={() => {
            setQuestion(null);
            onChanged();
          }}
        />
      )}
      <ConfirmDialog
        open={question?.ask === 'remove'}
        title={`Remove “${pack.name}” ${question?.ask === 'remove' ? question.version : ''}?`}
        confirmLabel="Remove the pack"
        danger
        onConfirm={() => (question?.ask === 'remove' ? remove(question.version) : undefined)}
        onClose={() => setQuestion(null)}
      >
        All its files are deleted. Your models, data and runs stay. You can install it again.
      </ConfirmDialog>
    </Card>
  );
}

const FILE_QUESTIONS = {
  file: {
    title: (pack: Pack) => `Install “${pack.name}” from a file`,
    text: 'For a computer without internet. Save the file on another computer first. The app checks it against its signed list, as it does with a download.',
    submit: 'Install from this file',
    started: 'the installation has started.',
  },
  save: {
    title: (pack: Pack) => `Save “${pack.name}” as a file`,
    text: 'For another computer without internet, with the same system. This computer loads the pack and writes one large file.',
    submit: 'Load and save',
    started: 'the file is being written.',
  },
};

/** The app cuts longer names of new files, and the ending would be lost. */
const LONGEST_NAME = 60;
const PACK_FILES = [{ name: 'Pack', extensions: ['nxpack'] }];

interface FileQuestionProps {
  pack: Pack;
  ask: keyof typeof FILE_QUESTIONS;
  onClose: () => void;
  onStarted: () => void;
}

function FileQuestion({ pack, ask, onClose, onStarted }: FileQuestionProps) {
  const words = FILE_QUESTIONS[ask];
  // The app keeps the path of what the user chooses, and gives the window only this.
  const [chosen, setChosen] = useState<FileHandle | null>(null);
  const files = window.nx?.files;
  const form = useForm({
    initial: { path: '' },
    validate: ({ path }) => {
      if (!path.trim())
        return { path: chosen ? 'Enter a name.' : 'Enter the folder and the name of the file.' };
      const isLong = chosen?.kind === 'folder' && path.trim().length > LONGEST_NAME;
      return { path: isLong ? `Use a name of at most ${LONGEST_NAME} letters.` : null };
    },
    onSubmit: async ({ path }) => {
      let place: unknown = path.trim();
      if (chosen?.kind === 'folder') place = { $handle: chosen.id, child: path.trim() };
      else if (chosen) place = { $handle: chosen.id };
      const request = { params: { path: { kind: pack.kind } }, body: { path: place as string } };
      await unwrap(
        ask === 'file'
          ? engine.POST('/api/v1/compute/packs/{kind}/install-from-file', request)
          : engine.POST('/api/v1/compute/packs/{kind}/save-to-file', request),
      );
      if (chosen) await files?.release([chosen.id]);
      announce(`${pack.name}: ${words.started}`);
      onStarted();
    },
  });
  async function choose() {
    const [found] =
      (await files?.choose(
        ask === 'file'
          ? { kind: 'file', title: words.title(pack), filters: PACK_FILES }
          : { kind: 'folder', title: words.title(pack) },
      )) ?? [];
    if (!found) return;
    setChosen(found);
    const name = `${pack.name} ${pack.newest_version ?? ''}`.trim();
    form.set('path', ask === 'file' ? found.name : `${name}.nxpack`);
  }
  return (
    <Dialog open title={words.title(pack)} onClose={onClose}>
      <p>{words.text}</p>
      {ask === 'save' && (
        <KeyValueList
          items={[
            { label: 'To load', value: formatBytes(pack.download_bytes) },
            { label: 'Comes from', value: pack.hosts?.join(', ') },
          ]}
        />
      )}
      <Form form={form} submitLabel={words.submit} onCancel={onClose}>
        <TextField
          label="File"
          hint={
            chosen?.kind === 'folder'
              ? `In the folder ${chosen.name}. The name ends in .nxpack.`
              : 'With its folder. The name ends in .nxpack.'
          }
          {...form.field('path')}
          onChange={(value) => {
            // Another name in the chosen folder is fine. Other words for a chosen file are a path.
            if (chosen?.kind === 'file') setChosen(null);
            form.set('path', value);
          }}
        />
        {files && (
          <div>
            <Button icon="folder" onClick={choose}>
              {ask === 'file' ? 'Choose the file' : 'Choose the folder'}
            </Button>
          </div>
        )}
      </Form>
    </Dialog>
  );
}
