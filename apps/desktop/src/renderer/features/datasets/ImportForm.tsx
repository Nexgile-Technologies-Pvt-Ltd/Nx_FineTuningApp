/** Look at a file before it is read: its format, its columns, its first records, and who wrote it. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  ErrorState,
  formatNumber,
  Load,
  Notice,
  plural,
  RadioField,
  SelectField,
  StatusLabel,
  TextAreaField,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';
import {
  type FilePreview,
  type ImportSettings,
  type SampleRecord,
  type Side,
  type StoredFile,
  useAction,
  type Version,
} from './api';
import { messageText, ROLE_NAMES, roleName, SHAPE, SIDE, SIDES } from './labels';
import { type ChosenModel, ModelField } from './ModelField';

type ColumnMap = NonNullable<ImportSettings['columns']>;
type RoleName = (typeof ROLE_NAMES)[number]['value'];

const COLUMNS: ReadonlyArray<[keyof ColumnMap, string]> = [
  ['question', 'Question'],
  ['answer', 'Answer'],
  ['worse_answer', 'Worse answer (optional)'],
  ['system', 'Instruction for the model (optional)'],
  ['category', 'Category (optional)'],
];

const ENCODINGS = [
  { value: 'utf-8', label: 'UTF-8' },
  { value: 'cp1252', label: 'Windows, Western Europe (1252)' },
  { value: 'cp1250', label: 'Windows, Central Europe (1250)' },
  { value: 'cp1251', label: 'Windows, Cyrillic (1251)' },
  { value: 'cp1256', label: 'Windows, Arabic (1256)' },
  { value: 'shift_jis', label: 'Japanese (Shift JIS)' },
  { value: 'gb18030', label: 'Chinese (GB 18030)' },
  { value: 'euc_kr', label: 'Korean (EUC-KR)' },
  { value: 'utf-16', label: 'UTF-16' },
];

function RecordText({ record }: { record: SampleRecord }) {
  const parts = [
    ...record.messages.map((message) => ({ who: roleName(message.role), message })),
    ...record.chosen.map((message) => ({ who: 'Better answer', message })),
    ...record.rejected.map((message) => ({ who: 'Worse answer', message })),
  ];
  return (
    <dl className="ds-pairs">
      {parts.map(({ who, message }, index) => (
        // The messages of a record never change their order.
        // biome-ignore lint/suspicious/noArrayIndexKey: two messages can be the same
        <div key={index}>
          <dt>{message.learn ? who : `${who}, only as context`}</dt>
          <dd dir="auto">{messageText(message)}</dd>
        </div>
      ))}
    </dl>
  );
}

function Records({ preview }: { preview: FilePreview }) {
  return (
    <ol className="ds-trail" aria-label="First records of the file">
      {preview.records.map((record) => (
        <li key={record.place} className="nx-stack">
          <div className="nx-row">
            {record.problem ? (
              <StatusLabel tone="bad">Left out</StatusLabel>
            ) : (
              <StatusLabel tone="good">Comes in</StatusLabel>
            )}
            <strong>
              {preview.container === 'parquet' ? 'Row' : 'Line'} {formatNumber(record.place)}
            </strong>
            {record.shape && <span>{SHAPE[record.shape]}</span>}
            {record.category && <span>Category: {record.category}</span>}
          </div>
          {record.problem ? (
            <>
              <p>{record.problem}</p>
              {record.excerpt && (
                <p className="ds-text ds-quote" dir="auto">
                  {record.excerpt}
                </p>
              )}
            </>
          ) : (
            <RecordText record={record} />
          )}
          {record.notes.map((note) => (
            <Notice key={note} tone="warn">
              {note}
            </Notice>
          ))}
        </li>
      ))}
    </ol>
  );
}

/** What the first 1,000 records say about the whole file. */
function Counts({ preview }: { preview: FilePreview }) {
  const good = preview.looked_at - preview.skipped;
  const shapes = Object.entries(preview.shapes).map(
    ([shape, count]) => `${SHAPE[shape as keyof typeof SHAPE]} (${formatNumber(count)})`,
  );
  const ignored = Object.entries(preview.ignored).map(
    ([name, count]) => `${name} (${formatNumber(count)})`,
  );
  return (
    <>
      <p role="status">
        Of the first {plural(preview.looked_at, 'record', 'records')}, {formatNumber(good)} can come
        in and {formatNumber(preview.skipped)} would be left out.
        {shapes.length > 0 && ` Formats: ${shapes.join(', ')}.`}
      </p>
      <p>
        A record without an answer, or with a role that nobody knows, is left out. Conversations
        with several turns stay whole. Nothing is left out without a note.
      </p>
      {ignored.length > 0 && (
        <Notice tone="info" title="These fields have no place in a row, so they stay behind">
          {ignored.join(', ')}
        </Notice>
      )}
      {preview.models
        .filter((model) => model.refused)
        .map((model) => (
          <Notice
            key={model.model_id}
            tone="bad"
            title={`Rows written by ${model.model_id} stay out`}
          >
            {model.refused}
          </Notice>
        ))}
    </>
  );
}

export function ImportForm(props: {
  version: Version;
  file: StoredFile;
  onStarted: () => void;
  onCancel: () => void;
}) {
  const { version, file, onStarted, onCancel } = props;
  const [encoding, setEncoding] = useState('');
  const [columns, setColumns] = useState<ColumnMap | null>(null);
  const [roles, setRoles] = useState<Readonly<Record<string, RoleName>>>({});
  const [side, setSide] = useState<Side | ''>('');
  const [writer, setWriter] = useState<'people' | 'model' | 'in_file' | ''>('');
  const [model, setModel] = useState<ChosenModel | null>(null);
  const [licence, setLicence] = useState('');
  const action = useAction();

  const settings: ImportSettings = {
    encoding: encoding || null,
    columns,
    roles,
    split: side || null,
    written_by: writer || null,
    model_id: writer === 'model' ? (model?.id ?? null) : null,
    licence: licence.trim(),
  };
  // The licence text changes nothing in the preview.
  const asked = JSON.stringify({ ...settings, licence: '' });
  const preview = useRequest(
    (signal) =>
      unwrap(
        engine.POST('/api/v1/datasets/files/{digest}/preview', {
          params: { path: { digest: file.digest } },
          body: {
            settings: JSON.parse(asked) as ImportSettings,
            project_id: version.project_id,
            line_id: version.line_id,
          },
          signal,
        }),
      ),
    [file.digest, asked],
  );
  // The settings stay on the screen while the next preview loads.
  const [seen, setSeen] = useState<FilePreview | null>(null);
  const guessed = useRef(false);
  const latest = preview.status === 'ready' ? preview.data : null;
  useEffect(() => {
    if (!latest) return;
    setSeen(latest);
    if (!guessed.current && latest.suggested && latest.columns.length > 0) {
      guessed.current = true;
      setColumns(latest.suggested);
    }
  }, [latest]);
  const unknownRoles = [...new Set([...Object.keys(roles), ...(seen?.unknown_roles ?? [])])];
  const hasOwnRows = (seen?.shapes.rows ?? 0) > 0;

  const wrong =
    preview.status !== 'ready'
      ? 'The file has not been looked at yet.'
      : preview.data.looked_at === preview.data.skipped
        ? 'None of the first records can come in.'
        : writer === ''
          ? 'Say who wrote the answers.'
          : writer === 'model' && model?.allowed !== true
            ? model
              ? 'The licence gate has not allowed this model.'
              : 'Choose the model that wrote the answers.'
            : settings.licence === ''
              ? 'Say what allows you to use this data.'
              : null;

  return (
    <div className="nx-stack">
      <h3>{file.name}</h3>
      {seen && seen.container !== 'parquet' && (
        <SelectField
          label="Text encoding"
          hint={
            seen.encoding_guessed && !encoding
              ? 'This is a guess, because the file does not say it. Look at the letters below, and choose another one if they are wrong.'
              : 'Change it only when letters below look wrong.'
          }
          value={encoding}
          onChange={setEncoding}
          options={[
            { value: '', label: `Found by the app (${seen.encoding ?? 'not known'})` },
            ...ENCODINGS,
          ]}
        />
      )}
      {seen && seen.columns.length > 0 && (
        <fieldset className="nx-field nx-fieldset">
          <legend className="nx-label">What the columns hold</legend>
          <div className="nx-hint">The app does not know these names, so please check its guess.</div>
          <div className="ds-choices">
            {COLUMNS.map(([name, label]) => (
              <SelectField
                key={name}
                label={label}
                value={columns?.[name] ?? ''}
                onChange={(column) => {
                  guessed.current = true;
                  setColumns({ ...columns, [name]: column || null });
                }}
                options={[
                  { value: '', label: 'None' },
                  ...seen.columns.map((column) => ({ value: column, label: column })),
                ]}
              />
            ))}
          </div>
        </fieldset>
      )}
      {unknownRoles.length > 0 && (
        <fieldset className="nx-field nx-fieldset">
          <legend className="nx-label">Roles that the app does not know</legend>
          <div className="nx-hint">Without a choice, records with such a role are left out.</div>
          <div className="ds-choices">
            {unknownRoles.map((role) => (
              <SelectField<RoleName | 'none'>
                key={role}
                label={`“${role}” is`}
                value={roles[role] ?? 'none'}
                onChange={(meaning) => {
                  const { [role]: _, ...others } = roles;
                  setRoles(meaning === 'none' ? others : { ...others, [role]: meaning });
                }}
                options={[{ value: 'none', label: 'Leave these records out' }, ...ROLE_NAMES]}
              />
            ))}
          </div>
        </fieldset>
      )}
      <RadioField
        label="Who wrote the answers?"
        hint="Many model providers forbid that their answers train another model. If you do not know it, ask the person who gave you the file."
        value={writer}
        onChange={setWriter}
        options={[
          { value: 'people', label: 'People' },
          { value: 'model', label: 'A model' },
          ...(hasOwnRows || writer === 'in_file'
            ? [
                {
                  value: 'in_file' as const,
                  label: 'It is in the file',
                  hint: 'This app wrote the file, and each row names its writer.',
                },
              ]
            : []),
        ]}
      />
      {writer === 'model' && (
        <ModelField
          label="Model that wrote the answers"
          hint="The licence gate asks the same as for a teacher in this app."
          purpose="teacher"
          projectId={version.project_id}
          lineId={version.line_id}
          value={model}
          onChange={setModel}
        />
      )}
      <TextAreaField
        label="What allows you to use this data"
        hint="For example a licence, a contract, or “Our own data”. It stays with the dataset and its exports."
        rows={2}
        maxLength={500}
        value={licence}
        onChange={setLicence}
      />
      <SelectField<Side | ''>
        label="Where the rows go"
        value={side}
        onChange={setSide}
        options={[
          { value: '', label: 'As the file says, and otherwise to training' },
          ...SIDES.map((it) => ({ value: it, label: `All to ${SIDE[it].toLowerCase()}` })),
        ]}
      />
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        <Button
          variant="primary"
          busy={action.busy}
          blockedReason={wrong}
          onClick={() =>
            void action.run(async () => {
              await unwrap(
                engine.POST('/api/v1/datasets/versions/{version_id}/imports', {
                  params: { path: { version_id: version.id } },
                  body: { digest: file.digest, name: file.name, settings },
                }),
              );
              announce('The import has started.');
              onStarted();
            })
          }
        >
          Import the file
        </Button>
        <Button onClick={onCancel}>Choose another file</Button>
      </div>
      <section className="nx-stack" aria-label="Preview of the file">
        <Load state={preview} loadingLabel="Reading the first records">
          {(found) => (
            <>
              <Counts preview={found} />
              <Records preview={found} />
            </>
          )}
        </Load>
      </section>
    </div>
  );
}
