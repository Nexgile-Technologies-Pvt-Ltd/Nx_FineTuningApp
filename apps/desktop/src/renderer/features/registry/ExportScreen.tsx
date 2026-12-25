/** Takes one version out of the app, as files that other programs can read (REG-9). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  ErrorState,
  Form,
  formatBytes,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  TextAreaField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { saveFile } from './save';
import { Licences } from './words';

type Choice = Schemas['ExportChoice'];
type Export = Schemas['ExportView'];
type Part = Schemas['PartView'];

export function ExportScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const choice = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/versions/{version_id}/export', {
          params: { path: { version_id: id } },
          signal,
        }),
      ),
    [id],
  );
  const [made, setMade] = useState<Export>();
  return (
    <Load state={choice} loadingLabel="Looking at what an export can hold">
      {(loaded) => (
        <div className="nx-stack">
          <PageHeader
            title={`Export ${loaded.line_name}, ${loaded.version_name}`}
            trail={<Link to={`/registry/versions/${id}`}>{loaded.version_name}</Link>}
          >
            You get one ZIP file with open formats and a guide. The model runs from it without this
            app.
          </PageHeader>
          {made ? (
            <Made made={made} onChange={() => setMade(undefined)} />
          ) : (
            <Choose id={id} choice={loaded} onMade={setMade} />
          )}
          <Licences licences={loaded.licences} />
        </div>
      )}
    </Load>
  );
}

function Choose(props: { id: string; choice: Choice; onMade: (made: Export) => void }) {
  const { id, choice, onMade } = props;
  const datasets = choice.datasets.filter((it) => !it.reason);
  const { tests } = choice;
  const blind = tests.filter((it) => it.can_open_blind);
  const form = useForm({
    initial: { base: false, datasets: true, tests: true, blind: false, reason: '' },
    validate: (values) => ({
      reason:
        values.tests && values.blind && !values.reason.trim()
          ? 'Write why the blind cases have to leave the app.'
          : null,
    }),
    onSubmit: async (values) =>
      onMade(
        await unwrap(
          engine.POST('/api/v1/registry/versions/{version_id}/export', {
            params: { path: { version_id: id } },
            body: {
              base: values.base,
              datasets: values.datasets,
              tests: values.tests,
              blind_reason: values.tests && values.blind ? values.reason.trim() : null,
            },
          }),
        ),
      ),
  });
  const { values } = form;
  return (
    <Card title="What goes into the file">
      <Form form={form} submitLabel="Prepare the export">
        <div>
          <p>
            Always: the settings, the results of the tests, the licences, a guide, and these files
            of the version.
          </p>
          <Parts parts={choice.model} />
        </div>
        {choice.base.reason ? (
          <LeftOut what={`The base model, ${choice.base.name}`} reason={choice.base.reason} />
        ) : (
          <CheckboxField
            label={`The base model, ${choice.base.name} (${formatBytes(choice.base.size_bytes)})`}
            hint="Without it, the guide says where to get exactly this base model."
            checked={values.base}
            onChange={(checked) => form.set('base', checked)}
          />
        )}
        {datasets.length > 0 && (
          <CheckboxField
            label={plural(datasets.length, 'dataset', 'datasets')}
            hint={datasets.map((it) => it.name).join('; ')}
            checked={values.datasets}
            onChange={(checked) => form.set('datasets', checked)}
          />
        )}
        {choice.datasets.map(
          (it) => it.reason && <LeftOut key={it.name} what={it.name} reason={it.reason} />,
        )}
        {tests.length > 0 && (
          <CheckboxField
            label="The open test cases"
            hint={tests
              .map(
                (it) =>
                  `${it.name}, version ${it.version}: ${plural(it.open_cases, 'case', 'cases')}`,
              )
              .join('; ')}
            checked={values.tests}
            onChange={(checked) => form.set('tests', checked)}
          />
        )}
        {values.tests && blind.length > 0 && (
          <>
            <CheckboxField
              label="Also the blind test cases"
              hint={blind
                .map((it) => `${it.name}: ${plural(it.blind_cases, 'case', 'cases')}`)
                .join('; ')}
              checked={values.blind}
              onChange={(checked) => form.set('blind', checked)}
            />
            {values.blind && (
              <>
                <Notice tone="warn" title="This uses up the blind cases for good">
                  Whoever has seen them can train for them. After this export they count as seen,
                  and a later version needs new blind cases to prove that it is better.
                </Notice>
                <TextAreaField
                  label="Why the blind cases have to leave the app"
                  hint="It is kept in the activity log."
                  maxLength={2000}
                  {...form.field('reason')}
                />
              </>
            )}
          </>
        )}
      </Form>
    </Card>
  );
}

function Parts({ parts }: { parts: readonly Part[] }) {
  return (
    <ul>
      {parts.map((part) => (
        <li key={part.name}>
          {part.name}, {formatBytes(part.size_bytes)}
          {part.reason && (
            <>
              . <strong>Not in the export:</strong> {part.reason}
            </>
          )}
        </li>
      ))}
    </ul>
  );
}

function LeftOut({ what, reason }: { what: string; reason: string }) {
  return (
    <p>
      <strong>{what}</strong> cannot be in the export. {reason}
    </p>
  );
}

/** A file on FAT32 has to be smaller than this. */
const LARGEST_ON_FAT32 = 2 ** 32;

function Made({ made, onChange }: { made: Export; onChange: () => void }) {
  const [writing, setWriting] = useState(false);
  const [saved, setSaved] = useState(false);
  const [problem, setProblem] = useState<Problem>();

  async function save() {
    setProblem(undefined);
    setSaved(false);
    setWriting(true);
    try {
      const path = `/api/v1/registry/exports/${made.id}/file`;
      setSaved(await saveFile(path, {}, made.file_name, made.size_bytes));
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setWriting(false);
    }
  }

  return (
    <Card title="The export is ready">
      <KeyValueList
        items={[
          { label: 'File', value: made.file_name },
          { label: 'Size', value: formatBytes(made.size_bytes) },
          { label: 'Made', value: formatDateTime(made.made_at) },
          { label: 'Holds', value: plural(made.files.length, 'file', 'files') },
          {
            label: 'Signature',
            value: made.is_signed
              ? 'The signature of the version is in it.'
              : 'This version is not signed. Another workspace cannot tell who made it.',
          },
        ]}
      />
      {made.left_out.length > 0 && (
        <Notice tone="info" title="Not in the file">
          <ul>
            {made.left_out.map((it) => (
              <li key={it.what}>
                <strong>{it.what}</strong>: {it.reason}
              </li>
            ))}
          </ul>
        </Notice>
      )}
      {made.size_bytes >= LARGEST_ON_FAT32 && (
        <Notice tone="info" title="The file is larger than 4 GB">
          A USB stick needs the file system exFAT or NTFS for it. Many sticks come with FAT32.
        </Notice>
      )}
      <p>
        The file is not encrypted. Whoever has it can read everything in it, also the rows of the
        datasets.
      </p>
      <p role="status">{writing && 'Writing the file. A large one takes some minutes.'}</p>
      {problem && <ErrorState problem={problem} compact />}
      {saved && (
        <Notice tone="good" title="The export is written">
          Start with README.md in the ZIP file. It says how to serve the model.
        </Notice>
      )}
      <div className="nx-form-buttons">
        <Button onClick={onChange} blockedReason={writing ? 'The file is being written.' : null}>
          Change what goes into it
        </Button>
        <Button variant="primary" busy={writing} onClick={save}>
          Save the file
        </Button>
      </div>
    </Card>
  );
}
