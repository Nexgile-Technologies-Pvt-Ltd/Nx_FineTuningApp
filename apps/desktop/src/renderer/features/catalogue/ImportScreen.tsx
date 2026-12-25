/** Bring a model that is not in the catalogue: from Hugging Face, a private server or a folder. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  Form,
  formatBytes,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  SelectField,
  StatusLabel,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { AddressesCard } from './AddressesCard';
import { LoadProgress, NO_ACCESS } from './LoadProgress';
import { TokenDialog } from './TokenForm';
import {
  type Candidate,
  Digest,
  formatTokens,
  LicenceLabel,
  type ModelAddress,
  type NewLook,
  NotLegalAdvice,
  Source,
  USES,
} from './words';

const FOLDER = 'folder';

export function ImportScreen() {
  const [found, setFound] = useState<{
    source: NewLook;
    candidate: Candidate;
  } | null>(null);
  const addresses = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/catalogue/addresses', { signal })),
    [],
  );
  return (
    <div className="nx-stack">
      <PageHeader title="Import a model" trail={<Link to="/catalogue">Model catalogue</Link>}>
        For a model that is not in the catalogue. The app takes only safetensors weights, keeps to
        one fixed version, and never runs code that comes with a model.
      </PageHeader>
      <Imports />
      <Load state={addresses} loadingLabel="Loading addresses">
        {(list) => (
          <>
            <WhereCard
              addresses={list}
              onFound={(source, candidate) => setFound({ source, candidate })}
              onChanged={addresses.reload}
            />
            {found && (
              <CandidateCard
                key={`${found.candidate.came_from} ${found.candidate.revision}`}
                {...found}
                onLicence={(source, candidate) => setFound({ source, candidate })}
                onStarted={() => setFound(null)}
              />
            )}
            <AddressesCard addresses={list} onChanged={addresses.reload} />
          </>
        )}
      </Load>
    </div>
  );
}

/** Imports that run or wait. A finished one becomes a line in the catalogue. */
function Imports() {
  const loads = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/catalogue/loads', { signal })),
    [],
  );
  const reload = () => {
    if (loads.status !== 'loading') loads.reload();
  };
  useLiveReload(['jobs'], reload);
  const found = loads.status === 'ready' ? loads.data : null;
  const imports = found?.filter((load) => load.is_import) ?? [];

  const before = useRef(new Map<string, string>());
  const [arrived, setArrived] = useState<{ id: string; name: string } | null>(null);
  useEffect(() => {
    if (!found) return;
    const now = new Map(
      found.filter((load) => load.is_import).map((load) => [load.model_id, load.name]),
    );
    for (const [id, name] of before.current) {
      if (now.has(id)) continue;
      // It is not under way any more. When the catalogue knows it, the import has worked.
      void engine
        .GET('/api/v1/catalogue/models/{model_id}', {
          params: { path: { model_id: id } },
        })
        .then(({ response }) => {
          if (!response.ok) return;
          setArrived({ id, name });
          announce(`${name} is in the catalogue now.`);
        });
    }
    before.current = now;
  }, [found]);

  return (
    <>
      {arrived && (
        <Notice tone="good" title={`“${arrived.name}” is in the catalogue now`}>
          <Link to={`/catalogue/models/${encodeURIComponent(arrived.id)}`}>Open the model</Link>
        </Notice>
      )}
      {imports.length > 0 && (
        <Card title="Imports under way">
          <div className="nx-stack">
            {imports.map((load) => (
              <LoadProgress key={load.id} load={load} onChanged={reload} />
            ))}
          </div>
        </Card>
      )}
    </>
  );
}

function look(body: NewLook): Promise<Candidate> {
  return unwrap(engine.POST('/api/v1/catalogue/import/look', { body }));
}

function WhereCard(props: {
  addresses: ModelAddress[];
  onFound: (source: NewLook, candidate: Candidate) => void;
  onChanged: () => void;
}) {
  const { addresses, onFound, onChanged } = props;
  const [asksToken, setAsksToken] = useState(false);
  const [noAccess, setNoAccess] = useState<Problem | null>(null);
  const form = useForm({
    initial: {
      place: addresses[0]?.id ?? FOLDER,
      repository: '',
      revision: '',
      folder: '',
      name: '',
    },
    validate: (values) =>
      values.place === FOLDER
        ? {
            folder: values.folder.trim() ? null : 'Enter the whole path of the folder.',
          }
        : {
            repository: /^[\w.-]+\/[\w.-]+$/.test(repositoryOf(values.repository))
              ? null
              : 'Enter the owner and the model, for example “owner/model”.',
          },
    onSubmit: async (values) => {
      setNoAccess(null);
      const source: NewLook =
        values.place === FOLDER
          ? {
              allow: false,
              folder: values.folder.trim(),
              name: values.name.trim() || null,
            }
          : {
              allow: true,
              address_id: values.place,
              repository: repositoryOf(values.repository),
              revision: values.revision.trim() || null,
            };
      try {
        onFound(source, await look(source));
      } catch (error) {
        const problem = toProblem(error);
        if (problem.code !== NO_ACCESS) throw error;
        setNoAccess(problem);
      }
      onChanged();
    },
  });
  const address = addresses.find((it) => it.id === form.values.place);
  return (
    <Card title="Where is the model?">
      <Form
        form={form}
        submitLabel={address && !address.is_allowed ? 'Allow and look' : 'Look at the model'}
      >
        <SelectField<string>
          label="Place"
          options={[
            ...addresses.map((it) => ({ value: it.id, label: it.name })),
            { value: FOLDER, label: 'A folder on this computer' },
          ]}
          {...form.field('place')}
        />
        {address ? (
          <>
            <TextField
              label="Model"
              hint="The owner and the model, for example “owner/model”. You can also paste the address of its page."
              dir="ltr"
              autoComplete="off"
              {...form.field('repository')}
            />
            <TextField
              label="Version"
              hint="A branch, a tag or a commit. Without one, the app takes the newest version and keeps to it."
              dir="ltr"
              optional
              {...form.field('revision')}
            />
          </>
        ) : (
          <>
            <TextField
              label="Folder"
              hint="The whole path, from its beginning. The app copies the files."
              dir="ltr"
              {...form.field('folder')}
            />
            <TextField
              label="Name of the model"
              hint="Without one, the app takes the name of the folder."
              optional
              {...form.field('name')}
            />
          </>
        )}
        {address && !address.is_allowed && (
          <Notice tone="info" title={`The app may not connect to ${address.name} yet`}>
            When you go on, you allow these addresses for loading models: {address.hosts.join(', ')}
            . You can take this back under Security, “Outgoing connections”.
          </Notice>
        )}
        {noAccess && (
          <Notice
            tone="warn"
            title={noAccess.detail}
            action={
              <Button size="small" onClick={() => setAsksToken(true)}>
                Enter a token
              </Button>
            }
          >
            {noAccess.next_step}
          </Notice>
        )}
      </Form>
      {asksToken && address && (
        <TokenDialog
          address={address}
          onClose={() => setAsksToken(false)}
          onSaved={() => {
            setAsksToken(false);
            setNoAccess(null);
            onChanged();
          }}
        />
      )}
    </Card>
  );
}

/** “https://huggingface.co/owner/model/tree/main” becomes “owner/model”. */
export function repositoryOf(text: string): string {
  const path = text.trim().replace(/^https?:\/\/[^/]+\//, '');
  return path === text.trim() ? path : path.split('/').slice(0, 2).join('/');
}

function CandidateCard(props: {
  source: NewLook;
  candidate: Candidate;
  onLicence: (source: NewLook, candidate: Candidate) => void;
  onStarted: () => void;
}) {
  const { source, candidate, onLicence, onStarted } = props;
  const lacks = candidate.needed_bytes > candidate.free_bytes;
  const unknown = candidate.decision.code === 'unknown_terms';
  const refused = !candidate.decision.allowed && !candidate.needs_approval && !unknown;
  return (
    <Card title={candidate.name}>
      <div className="nx-stack">
        <KeyValueList
          items={[
            { label: 'Comes from', value: candidate.came_from },
            ...(candidate.revision
              ? [
                  {
                    label: 'Fixed version',
                    value: <Digest value={candidate.revision} />,
                  },
                ]
              : []),
            {
              label: 'To load',
              value: `${formatBytes(candidate.size_bytes)} in ${plural(candidate.file_count, 'file', 'files')}. ${formatBytes(candidate.free_bytes)} are free.`,
            },
            {
              label: 'Kind',
              value: `${USES[candidate.use]} (${candidate.architecture})`,
            },
            {
              label: 'Context length',
              value: formatTokens(candidate.context_length),
            },
            {
              label: 'Licence',
              value: (
                <>
                  <LicenceLabel
                    name={candidate.licence?.name ?? null}
                    kind={candidate.licence_class}
                  />{' '}
                  {candidate.licence_note}{' '}
                  {candidate.licence?.url && <Source url={candidate.licence.url}>Read it</Source>}
                </>
              ),
            },
          ]}
        />
        {candidate.newest_revision && (
          <Notice tone="info" title="The publisher shows a newer version">
            It is <Digest value={candidate.newest_revision} />. You asked for an older one.
          </Notice>
        )}
        {candidate.warnings.map((text) => (
          <Notice key={text} tone="warn">
            {text}
          </Notice>
        ))}
        {lacks && (
          <Notice tone="bad" title="There is not enough space">
            The app needs {formatBytes(candidate.needed_bytes)}. Free some space on this disk first.
          </Notice>
        )}
        {candidate.left_out.length > 0 && <LeftOut items={candidate.left_out} />}
        {refused && (
          <Notice tone="bad" title={candidate.decision.reason}>
            {candidate.decision.next_step}
          </Notice>
        )}
        {unknown && <LicenceQuestion source={source} onFound={onLicence} />}
        {!refused && !unknown && (
          <ImportForm
            key={String(candidate.needs_approval)}
            source={source}
            candidate={candidate}
            blocked={lacks ? 'There is not enough space on this disk.' : null}
            onStarted={onStarted}
          />
        )}
        <NotLegalAdvice />
      </div>
    </Card>
  );
}

function LeftOut({ items }: { items: Candidate['left_out'] }) {
  return (
    <details>
      <summary>Files that stay out</summary>
      <ul>
        {items.map((item) => (
          <li key={item.reason}>
            {item.reason}: {item.names.slice(0, 5).join(', ')}
            {item.names.length > 5 && ` and ${item.names.length - 5} more`}
          </li>
        ))}
      </ul>
    </details>
  );
}

function LicenceQuestion(props: {
  source: NewLook;
  onFound: (source: NewLook, candidate: Candidate) => void;
}) {
  const form = useForm({
    initial: { licence: '' },
    validate: ({ licence }) => ({
      licence: licence.trim() ? null : 'Enter the name.',
    }),
    onSubmit: async ({ licence }) => {
      const source = { ...props.source, licence_name: licence.trim() };
      props.onFound(source, await look(source));
    },
  });
  return (
    <Form form={form} submitLabel="Use this licence">
      <Notice tone="warn" title="The files name no licence">
        Unknown terms mean no. Find out from the publisher which licence the model has.
      </Notice>
      <TextField
        label="Licence of the model"
        hint="Its name, or your contract with the publisher."
        {...form.field('licence')}
      />
    </Form>
  );
}

function ImportForm(props: {
  source: NewLook;
  candidate: Candidate;
  blocked: string | null;
  onStarted: () => void;
}) {
  const { source, candidate, blocked, onStarted } = props;
  const asks = candidate.needs_approval;
  const form = useForm({
    initial: { approved_by: '' },
    validate: (values) => ({
      approved_by: !asks || values.approved_by.trim() ? null : 'Enter who approved the licence.',
    }),
    onSubmit: async (values) => {
      const { allow: _, ...rest } = source;
      await unwrap(
        engine.POST('/api/v1/catalogue/import', {
          body: {
            ...rest,
            revision: candidate.revision,
            approved_by: values.approved_by.trim() || null,
          },
        }),
      );
      announce(`The import of ${candidate.name} has started.`);
      onStarted();
    },
  });
  return (
    <Form form={form} submitLabel="Import the model" blockedReason={blocked}>
      {asks ? (
        <>
          <Notice tone="warn" title="The app does not know this licence">
            Somebody in your company has to read it. The activity log notes who approved it. As a
            teacher, the model needs a legal approval on top.
          </Notice>
          <TextField label="Who approved this licence?" {...form.field('approved_by')} />
        </>
      ) : (
        <p>
          <StatusLabel tone="good">Allowed</StatusLabel> {candidate.decision.reason}
        </p>
      )}
    </Form>
  );
}
