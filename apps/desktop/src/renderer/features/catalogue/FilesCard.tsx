/** The files of one model: load, check, complete and delete them (CAT-2, CAT-3, NFR-10). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  Dialog,
  ErrorState,
  Form,
  formatBytes,
  formatDateTime,
  formatDuration,
  KeyValueList,
  Load,
  Notice,
  plural,
  type Problem,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { LoadProgress, NO_ACCESS } from './LoadProgress';
import { TokenDialog } from './TokenForm';
import { Digest, FilesLabel, GAPS, type ModelDetails, type ModelFiles, Source } from './words';

type Question = 'load' | 'folder' | 'add' | 'delete' | 'remove' | 'token';

export function FilesCard({ model }: { model: ModelDetails }) {
  const files = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models/{model_id}/files', {
          signal,
          params: { path: { model_id: model.id } },
        }),
      ),
    [model.id],
  );
  const reload = () => {
    if (files.status !== 'loading') files.reload();
  };
  useLiveReload(['jobs'], reload);
  return (
    <Card
      title="Files"
      actions={files.status === 'ready' && <FilesLabel state={files.data.state} />}
    >
      <Load state={files} loadingLabel="Looking at the files">
        {(found) => <Files model={model} files={found} reload={reload} />}
      </Load>
    </Card>
  );
}

function Files(props: { model: ModelDetails; files: ModelFiles; reload: () => void }) {
  const { model, files, reload } = props;
  const navigate = useNavigate();
  const [question, setQuestion] = useState<Question | null>(null);
  const [newest, setNewest] = useState<{
    is_newer: boolean;
    revision: string;
    url: string;
  }>();
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState<'check' | 'newest' | null>(null);
  const path = { params: { path: { model_id: model.id } } };
  const close = () => setQuestion(null);
  const isOpen = ['loading', 'paused', 'failed'].includes(files.state);
  const isHere = files.state === 'here';
  const canLoad = files.state === 'not_here' || files.state === 'damaged';

  async function act(what: 'check' | 'newest', work: () => Promise<void>) {
    setBusy(what);
    setProblem(null);
    try {
      await work();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
      reload();
    }
  }
  const check = () =>
    act('check', async () => {
      await unwrap(engine.POST('/api/v1/catalogue/models/{model_id}/files/check', path));
      announce('The check has started.');
    });
  const lookForNewer = () =>
    act('newest', async () => {
      const answer = await unwrap(
        engine.POST('/api/v1/catalogue/models/{model_id}/files/newest', path),
      );
      setNewest(answer);
      announce(answer.is_newer ? 'There is a newer version.' : 'This is the newest version.');
    });

  return (
    <div className="nx-stack">
      {files.state === 'damaged' && files.problem && (
        <Notice tone="bad" title={files.problem.detail}>
          {files.problem.next_step}
        </Notice>
      )}
      {files.load && (isOpen || files.is_checking) && (
        <LoadProgress load={files.load} onChanged={reload} />
      )}
      {files.problem?.code === NO_ACCESS && files.address && (
        <div>
          <Button onClick={() => setQuestion('token')}>Enter a token</Button>
        </div>
      )}
      {isHere && <Gaps files={files} onAdd={() => setQuestion('add')} />}
      {isHere && files.unproven.length > 0 && (
        <Notice tone="warn" title="The source named no digest for some files">
          The app could not prove that nothing changed on the way. It compares{' '}
          {plural(files.unproven.length, 'file', 'files')} from now on.
        </Notice>
      )}
      <Facts model={model} files={files} />
      {newest && (
        <Notice
          tone="info"
          title={newest.is_newer ? 'The publisher shows a newer version' : 'No newer version'}
        >
          {newest.is_newer ? (
            <>
              It is <Digest value={newest.revision} />. The app stays with{' '}
              <Digest value={model.revision ?? ''} />, so that your runs keep their meaning. You can
              import the newer one as another model.{' '}
              <Source url={newest.url}>See what changed</Source>
            </>
          ) : (
            'The publisher still shows the version that the app uses.'
          )}
        </Notice>
      )}
      {problem && <ErrorState problem={problem} compact />}
      <div className="nx-row">
        {canLoad && files.address && (
          <Button variant="primary" icon="download" onClick={() => setQuestion('load')}>
            {files.state === 'damaged' ? 'Load it again' : 'Download'}
          </Button>
        )}
        {canLoad && (
          <Button icon="folder" onClick={() => setQuestion('folder')}>
            Take it from a folder
          </Button>
        )}
        {isHere && (
          <Button busy={busy === 'check' || files.is_checking} onClick={check}>
            Check every byte
          </Button>
        )}
        {isHere && files.address && (
          <Button busy={busy === 'newest'} onClick={lookForNewer}>
            Look for a newer version
          </Button>
        )}
        {(isHere || files.state === 'damaged') && (
          <Button icon="trash" onClick={() => setQuestion('delete')}>
            Delete the files
          </Button>
        )}
        {model.kind === 'imported' && !isOpen && (
          <Button icon="trash" onClick={() => setQuestion('remove')}>
            Remove from the catalogue
          </Button>
        )}
      </div>

      <LoadQuestion
        open={question === 'load'}
        model={model}
        files={files}
        onClose={close}
        onStarted={reload}
      />
      {(question === 'folder' || question === 'add') && (
        <PathQuestion
          model={model}
          ask={question}
          onClose={close}
          onDone={() => {
            close();
            reload();
          }}
        />
      )}
      {question === 'token' && files.address && (
        <TokenDialog
          address={files.address}
          onClose={close}
          onSaved={() => {
            close();
            reload();
          }}
        />
      )}
      <ConfirmDialog
        open={question === 'delete'}
        danger
        title={`Delete the files of “${model.name}”?`}
        confirmLabel="Delete the files"
        onClose={close}
        onConfirm={async () => {
          const { files_are_gone } = await unwrap(
            engine.DELETE('/api/v1/catalogue/models/{model_id}/files', path),
          );
          announce(
            files_are_gone
              ? 'The files were deleted.'
              : 'Another workspace still uses the files, so they stay on the disk.',
          );
          reload();
        }}
      >
        This frees {formatBytes(files.size_bytes)}. The model stays in the catalogue, and you can
        load it again. A run that needs it loads it again too.
      </ConfirmDialog>
      <ConfirmDialog
        open={question === 'remove'}
        danger
        title={`Remove “${model.name}” from the catalogue?`}
        confirmLabel="Remove the model"
        onClose={close}
        onConfirm={async () => {
          await unwrap(engine.DELETE('/api/v1/catalogue/models/{model_id}', path));
          announce(`${model.name} was removed from the catalogue.`);
          navigate('/catalogue');
        }}
      >
        Its files are deleted too. You can import it again. A model that a model line has used
        cannot be removed.
      </ConfirmDialog>
    </div>
  );
}

function Facts({ model, files }: { model: ModelDetails; files: ModelFiles }) {
  if (files.state === 'not_here') {
    return (
      <p>
        {files.size_bytes === null
          ? 'The size of the files is not known.'
          : `The files take ${formatBytes(files.size_bytes)}. ${formatBytes(files.free_bytes)} are free on this disk.`}{' '}
        {files.address
          ? 'A run that needs the model loads it by itself, once the address is allowed.'
          : model.repository
            ? 'Your organisation has set that models come from no address, so take it from a folder.'
            : 'It came from a folder, so it can only come from a folder again.'}
      </p>
    );
  }
  if (!files.kept_at) return null;
  return (
    <KeyValueList
      items={[
        {
          label: 'On the disk',
          value: `${formatBytes(files.size_bytes)} in ${plural(files.file_count ?? 0, 'file', 'files')}`,
        },
        { label: 'Came from', value: files.came_from },
        {
          label: 'Fixed version',
          value: <Digest value={model.revision ?? ''} />,
        },
        { label: 'Loaded', value: formatDateTime(files.kept_at) },
        { label: 'Last full check', value: formatDateTime(files.checked_at) },
        {
          label: 'Digest of the weights',
          value: files.weights_digest && <Digest value={files.weights_digest} />,
        },
        ...(files.added.length > 0
          ? [{ label: 'Files that you added', value: files.added.join(', ') }]
          : []),
        { label: 'Folder', value: files.folder },
      ]}
    />
  );
}

function Gaps({ files, onAdd }: { files: ModelFiles; onAdd: () => void }) {
  if (files.gaps.length === 0) return null;
  const names = files.gaps.map((gap) => GAPS[gap]).join(' and ');
  return (
    <Notice
      tone="warn"
      title={`This model cannot be trained yet, because ${names} ${files.gaps.length > 1 ? 'are' : files.gaps[0] === 'tokenizer' ? 'are' : 'is'} missing`}
      action={
        <Button size="small" onClick={onAdd}>
          Add the missing files
        </Button>
      }
    >
      Look for them at the publisher, often in the chat version of the same model.
    </Notice>
  );
}

function LoadQuestion(props: {
  open: boolean;
  model: ModelDetails;
  files: ModelFiles;
  onClose: () => void;
  onStarted: () => void;
}) {
  const { open, model, files, onClose, onStarted } = props;
  const address = files.address;
  if (!address) return null;
  const lacks = files.needed_bytes !== null && files.needed_bytes > files.free_bytes;
  return (
    <ConfirmDialog
      open={open}
      title={`Download “${model.name}”?`}
      confirmLabel={address.is_allowed ? 'Download' : 'Allow and download'}
      onClose={onClose}
      onConfirm={async () => {
        await unwrap(
          engine.POST('/api/v1/catalogue/models/{model_id}/files/load', {
            params: { path: { model_id: model.id } },
            body: { allow: true },
          }),
        );
        announce(`The download of ${model.name} has started.`);
        onStarted();
      }}
    >
      <KeyValueList
        items={[
          { label: 'To load', value: formatBytes(files.missing_bytes) },
          { label: 'Free on this disk', value: formatBytes(files.free_bytes) },
          ...(files.seconds
            ? [{ label: 'Takes about', value: formatDuration(files.seconds) }]
            : []),
          {
            label: 'Comes from',
            value: `${model.repository} at ${address.name}`,
          },
          { label: 'Addresses', value: address.hosts.join(', ') },
        ]}
      />
      {lacks && (
        <Notice tone="warn" title="There is not enough space">
          The app needs {formatBytes(files.needed_bytes)}. Free some space on this disk first.
        </Notice>
      )}
      {!address.is_allowed && (
        <p>The app may then connect to these addresses to load models. Nothing else is sent.</p>
      )}
      <p>
        The app takes only safetensors weights and compares each file with a digest. You can pause
        the download, and it goes on after a break.
      </p>
    </ConfirmDialog>
  );
}

const PATH_QUESTIONS = {
  folder: {
    title: (name: string) => `Take “${name}” from a folder`,
    text: 'For a computer without internet. The folder has to hold the same version of the model, with all its files. The app copies them and compares each one with its digest.',
    label: 'Folder',
    submit: 'Copy the model',
    done: 'The copy has started.',
  },
  add: {
    title: (name: string) => `Add missing files to “${name}”`,
    text: 'Choose a folder with the tokenizer files, or one file with the chat template. Files that the model has already stay as they are.',
    label: 'Folder or file',
    submit: 'Add the files',
    done: 'The files were added.',
  },
};

function PathQuestion(props: {
  model: ModelDetails;
  ask: 'folder' | 'add';
  onClose: () => void;
  onDone: () => void;
}) {
  const { model, ask, onClose, onDone } = props;
  const words = PATH_QUESTIONS[ask];
  const form = useForm({
    initial: { path: '' },
    validate: (values) => ({
      path: values.path.trim() ? null : 'Enter the whole path.',
    }),
    onSubmit: async (values) => {
      const params = { path: { model_id: model.id } };
      const path = values.path.trim();
      if (ask === 'folder') {
        await unwrap(
          engine.POST('/api/v1/catalogue/models/{model_id}/files/load', {
            params,
            body: { folder: path, allow: false },
          }),
        );
      } else {
        await unwrap(
          engine.POST('/api/v1/catalogue/models/{model_id}/files/add', {
            params,
            body: { path },
          }),
        );
      }
      announce(words.done);
      onDone();
    },
  });
  return (
    <Dialog open title={words.title(model.name)} onClose={onClose}>
      <p>{words.text}</p>
      <Form form={form} submitLabel={words.submit} onCancel={onClose}>
        <TextField
          label={words.label}
          hint="The whole path, from its beginning."
          dir="ltr"
          {...form.field('path')}
        />
      </Form>
    </Dialog>
  );
}
