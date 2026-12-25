/** Brings a version from another workspace into this one (REG-9). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  CheckboxField,
  EmptyState,
  ErrorState,
  FileDrop,
  Form,
  formatBytes,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  SampleDataNotice,
  SelectField,
  TextAreaField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { type Received, sendFile, systemChooser } from './receive';
import { Licences } from './words';

type Line = Schemas['LineView'];
type Imported = Schemas['ImportedView'];

export function ImportScreen({ projectId }: Partial<ScreenProps>) {
  const [received, setReceived] = useState<Received>();
  const [done, setDone] = useState<Imported>();

  function forget() {
    if (!received) return;
    // The engine forgets the file by itself after a day, so a failure here changes nothing.
    void engine
      .DELETE('/api/v1/registry/imports/{import_id}', {
        params: { path: { import_id: received.id } },
      })
      .catch(() => undefined);
    setReceived(undefined);
  }

  return (
    <div className="nx-stack">
      <PageHeader title="Import a version" trail={<Link to="/registry">Model versions</Link>}>
        Choose a ZIP file that another workspace exported. You see what is in it before anything is
        added.
      </PageHeader>
      {done ? (
        <Done done={done} />
      ) : received ? (
        <Decide received={received} projectId={projectId} onDone={setDone} onCancel={forget} />
      ) : (
        <Choose onReceived={setReceived} />
      )}
    </div>
  );
}

function Choose({ onReceived }: { onReceived: (received: Received) => void }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>();
  const choose = systemChooser();

  async function look(send: () => Promise<Received>) {
    setBusy(true);
    setProblem(undefined);
    try {
      onReceived(await send());
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <Card title="The file">
      {busy ? (
        <p role="status">Reading the file and checking every part of it.</p>
      ) : (
        <FileDrop
          label="Export of a version"
          accept={['.zip']}
          multiple={false}
          onFiles={([file]) => {
            if (file) void look(() => sendFile(file));
          }}
          {...(choose
            ? {
                onChoose: async () => {
                  const send = await choose();
                  if (send) await look(send);
                },
              }
            : {})}
        />
      )}
      {problem && <ErrorState problem={problem} compact />}
    </Card>
  );
}

interface DecideProps {
  received: Received;
  projectId: string | null | undefined;
  onDone: (done: Imported) => void;
  onCancel: () => void;
}

function Decide({ received, projectId, onDone, onCancel }: DecideProps) {
  const lines = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/lines', {
          params: { query: projectId ? { project_id: projectId } : {} },
          signal,
        }),
      ),
    [projectId],
  );
  return (
    <>
      {received.sample_data && (
        <SampleDataNotice>Something in this file is made up. It is not a result.</SampleDataNotice>
      )}
      <Origin received={received} />
      <Card title="What is in the file">
        <KeyValueList
          items={[
            { label: 'Version', value: `${received.line_name}, v${received.number}` },
            { label: 'Base model', value: received.base_name },
            { label: 'Owner there', value: received.owner_name },
            {
              label: 'Exported',
              value: `${formatDateTime(received.made_at)}, with ${received.made_with}`,
            },
            {
              label: 'Size',
              value: `${formatBytes(received.size_bytes)}, ${plural(received.file_count, 'file', 'files')}`,
            },
            {
              label: 'Datasets',
              value:
                received.datasets
                  .map(
                    (it) =>
                      `${it.name}, version ${it.number}${it.folder ? '' : ' (only its name)'}`,
                  )
                  .join('; ') || 'None',
            },
            {
              label: 'Test sets',
              value:
                received.tests.map((it) => `${it.name}, version ${it.version}`).join('; ') ||
                'None',
            },
          ]}
        />
      </Card>
      <Licences licences={received.licences} />
      <Card title="Add it here">
        <Load
          state={lines}
          loadingLabel="Loading the model lines"
          isEmpty={(found) => found.length === 0}
          whenEmpty={
            <EmptyState
              title="There is no model line yet"
              action={<Link to="/projects">Open the projects</Link>}
            >
              A version belongs to a model line. Create one in a project, then import the file
              again.
            </EmptyState>
          }
        >
          {(found) => <Add received={received} lines={found} onDone={onDone} onCancel={onCancel} />}
        </Load>
      </Card>
    </>
  );
}

function Origin({ received }: { received: Received }) {
  const key = <code>{received.key_fingerprint}</code>;
  switch (received.key_state) {
    case 'active':
    case 'old':
      return <Notice tone="good" title="It was signed in this workspace" />;
    case 'trusted':
      return (
        <Notice tone="good" title="It was signed with a key that you trust">
          {key}
        </Notice>
      );
    case 'refused':
      return (
        <Notice tone="bad" title="You refused the key that signed this file">
          {key}. You can look at the version here, but it will not be loaded.
        </Notice>
      );
    case 'unknown':
      return (
        <Notice tone="warn" title="You do not know the key that signed this file yet">
          {key}. After the import, compare it with its owner, for example on the phone, and confirm
          it. The version is not loaded before that.
        </Notice>
      );
    default:
      return (
        <Notice tone="warn" title="This file is not signed">
          The app cannot tell who made it. The version is not loaded before you accept it.
        </Notice>
      );
  }
}

function Add(props: {
  received: Received;
  lines: readonly Line[];
  onDone: (done: Imported) => void;
  onCancel: () => void;
}) {
  const { received, lines, onDone, onCancel } = props;
  const same = lines.find((it) => it.name === received.line_name);
  const hasRows = received.datasets.some((it) => it.folder);
  const hasCases = received.tests.some((it) => it.path);
  const form = useForm({
    initial: { line: same?.id ?? '', note: '', datasets: hasRows, tests: hasCases },
    validate: (values) => ({
      line: values.line ? null : 'Choose the model line that the version belongs to.',
      note: values.note.trim() ? null : 'Write where the file comes from.',
    }),
    onSubmit: async (values) =>
      onDone(
        await unwrap(
          engine.POST('/api/v1/registry/imports/{import_id}', {
            params: { path: { import_id: received.id } },
            body: {
              line_id: values.line,
              note: values.note.trim(),
              with_datasets: values.datasets,
              with_tests: values.tests,
            },
          }),
        ),
      ),
  });
  return (
    <Form form={form} submitLabel="Import the version" onCancel={onCancel}>
      <SelectField
        label="Model line"
        hint="It becomes the next version of this line, as a candidate."
        options={[
          { value: '', label: 'Choose a model line' },
          ...lines.map((it) => ({ value: it.id, label: it.name })),
        ]}
        {...form.field('line')}
      />
      <TextAreaField
        label="Where does the file come from?"
        hint="For example the name of the team or company, and how you got it."
        maxLength={2000}
        {...form.field('note')}
      />
      {hasRows && (
        <CheckboxField
          label="Also add its datasets"
          hint="Each one becomes a dataset of its own. Yours do not change."
          checked={form.values.datasets}
          onChange={(checked) => form.set('datasets', checked)}
        />
      )}
      {hasCases && (
        <CheckboxField
          label="Also add its test sets"
          hint="Yours do not change. When the model line has none yet, the first one decides about its releases."
          checked={form.values.tests}
          onChange={(checked) => form.set('tests', checked)}
        />
      )}
    </Form>
  );
}

function Done({ done }: { done: Imported }) {
  return (
    <Card title={`${done.version_name} is imported`}>
      <p>
        It is a candidate and takes no traffic.{' '}
        {done.needs_decision && 'It is not loaded before you decide about its signature. '}
        <Link to={`/registry/versions/${done.version_id}`}>Open {done.version_name}</Link>
      </p>
      {done.datasets.length > 0 && (
        <ul aria-label="Datasets from the file">
          {done.datasets.map((it) => (
            <li key={it.name}>
              {it.version_id ? (
                <Link to={`/datasets/versions/${it.version_id}`}>{it.name}</Link>
              ) : (
                it.name
              )}
              {it.problem && `: ${it.problem}`}
              {it.version_id && it.has_same_digest && ': exactly the rows of the training.'}
            </li>
          ))}
        </ul>
      )}
      {done.tests.length > 0 && (
        <ul aria-label="Test sets from the file">
          {done.tests.map((it) => (
            <li key={it.name}>
              {it.test_set_id ? (
                <Link to={`/evaluation/test-sets/${it.test_set_id}`}>{it.name}</Link>
              ) : (
                it.name
              )}
              {it.problem && `: ${it.problem}`}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
