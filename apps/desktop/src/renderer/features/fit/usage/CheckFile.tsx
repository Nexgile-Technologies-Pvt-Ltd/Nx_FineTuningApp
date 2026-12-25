/** The second step: which column means what, the open questions, and what the app understood. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  type Column,
  DataTable,
  ErrorState,
  formatDate,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  NumberField,
  plural,
  type Problem,
  SelectField,
  TextField,
  toProblem,
  Toolbar,
  useRequest,
  useUnsavedChanges,
} from '@nexgile/ui';
import { type ReactNode, useEffect, useRef, useState } from 'react';
import { engine } from '../../../app/engine';
import { SkippedList } from './ReportView';
import {
  type Mapping,
  ownZone,
  type Preview,
  type Role,
  ROLES,
  type UsageFile,
  whole,
  zones,
} from './text';

type Line = Schemas['UsageLineView'];

const NOT_THERE = '';

export function CheckFile(props: {
  file: UsageFile;
  projectId: string;
  onStarted: (importId: string) => void;
  onBack: () => void;
}) {
  const { file, projectId } = props;
  const [mapping, setMapping] = useState<Mapping>(() => ({
    ...file.mapping,
    time_zone: file.mapping_name ? file.mapping.time_zone : ownZone(),
  }));
  const [saveAs, setSaveAs] = useState('');
  const [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const body = { project_id: projectId, mapping };
  const preview = useRequest(
    (signal) =>
      unwrap(
        engine.POST('/api/v1/fit/usage/files/{file_id}/preview', {
          params: { path: { file_id: file.id } },
          body,
          signal,
        }),
      ),
    [file.id],
  );
  // Each new answer is asked again, and the last preview stays until the next one is there.
  const key = JSON.stringify(mapping);
  const asked = useRef(key);
  useEffect(() => {
    if (asked.current === key || preview.status === 'loading') return;
    asked.current = key;
    preview.reload();
  }, [key, preview]);
  const waiting = preview.status === 'ready' && (preview.refreshing || preview.problem !== null);
  useUnsavedChanges(!busy);

  const change = (changes: Partial<Mapping>) => setMapping((old) => ({ ...old, ...changes }));
  const column = (role: Role): string => mapping.columns?.[role] ?? NOT_THERE;
  function setColumn(role: Role, name: string) {
    const columns = { ...mapping.columns };
    if (name === NOT_THERE) delete columns[role];
    else columns[role] = name;
    // A new column can write its dates or numbers in another way.
    const again =
      role === 'day' ? { date_order: null } : role === 'spend' ? { decimal_mark: null } : {};
    change({ columns, ...again });
  }

  async function start(found: Preview) {
    setBusy(true);
    setProblem(null);
    try {
      const started = await unwrap(
        engine.POST('/api/v1/fit/usage/imports', {
          body: {
            file_id: file.id,
            project_id: projectId,
            mapping: found.mapping,
            replace,
            save_as: saveAs.trim() || null,
          },
        }),
      );
      props.onStarted(started.id);
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  const texts = file.columns.filter((it) => it.is_text);
  const options = [
    { value: NOT_THERE, label: 'Not in the file' },
    ...file.columns
      .filter((it) => !it.is_text)
      .map((it) => ({
        value: it.name,
        label: it.examples[0] ? `${it.name} (${it.examples[0]})` : it.name,
      })),
  ];

  return (
    <div className="nx-stack">
      {file.mapping_name && (
        <Notice tone="info" title={`The saved answers “${file.mapping_name}” fit this file.`}>
          Check them once, then import.
        </Notice>
      )}
      <Card title={`Columns of “${file.name}”`}>
        <div className="nx-stack">
          <Toolbar label="Columns">
            {ROLES.map(({ role, label }) => (
              <SelectField<string>
                key={role}
                label={label}
                value={column(role)}
                onChange={(name) => setColumn(role, name)}
                options={options}
              />
            ))}
          </Toolbar>
          {texts.length > 0 && (
            <p className="nx-hint">
              Not read, because {texts.length === 1 ? 'it holds' : 'they hold'} texts such as
              prompts: {texts.map((it) => it.name).join(', ')}. To keep prompts, import them as
              traces, where personal data is checked first.
            </p>
          )}
        </div>
      </Card>
      <Load state={preview} loadingLabel="Reading the first lines">
        {(found) => {
          const open = found.questions.filter((it) => it.needed);
          const known = found.already_imported;
          return (
            <div className="nx-stack">
              <Card title="How to read it">
                <Answers
                  found={found}
                  mapping={mapping}
                  onChange={change}
                  hasColumn={(role) => column(role) !== NOT_THERE}
                />
              </Card>
              <Card title="What the app understood">
                <div className="nx-stack">
                  <p>
                    The first lines, as they will count. Days are counted in UTC. Please compare
                    them with your file.
                  </p>
                  <DataTable
                    label="The first lines of the file"
                    layout="fit"
                    columns={
                      found.lines.some((it) => it.problem)
                        ? LINE_COLUMNS
                        : LINE_COLUMNS.filter((it) => it.id !== 'problem')
                    }
                    rows={found.lines}
                    rowId={(line) => String(line.line)}
                  />
                  {found.skipped.length > 0 && (
                    <Notice
                      tone="warn"
                      title={`Some of the first ${plural(found.sample_lines, 'line', 'lines')} will not count.`}
                    >
                      <SkippedList skipped={found.skipped} />
                    </Notice>
                  )}
                </div>
              </Card>
              {known && (
                <Notice
                  tone="warn"
                  title={`This file was already imported on ${formatDateTime(known.started_at)}.`}
                >
                  <CheckboxField
                    label="Replace the earlier import with these answers"
                    checked={replace}
                    onChange={setReplace}
                  />
                </Notice>
              )}
              <TextField
                label="Save these answers for the next file"
                optional
                hint="Give them a name, such as “Monthly export”. The app then finds them by the names of the columns."
                value={saveAs}
                onChange={setSaveAs}
              />
              {problem && <ErrorState problem={problem} compact />}
              <div className="nx-row">
                <Button
                  variant="primary"
                  busy={busy}
                  onClick={() => void start(found)}
                  blockedReason={
                    open[0]?.text ??
                    (waiting ? 'The first lines are being read again.' : null) ??
                    (known && !replace
                      ? 'This file is already imported. Choose to replace it, or choose another file.'
                      : null)
                  }
                >
                  Import the file
                </Button>
                <Button onClick={props.onBack}>Choose another file</Button>
              </div>
            </div>
          );
        }}
      </Load>
    </div>
  );
}

function Answers(props: {
  found: Preview;
  mapping: Mapping;
  onChange: (changes: Partial<Mapping>) => void;
  hasColumn: (role: Role) => boolean;
}) {
  const { found, mapping, onChange, hasColumn } = props;
  const questions = new Map(found.questions.map((it) => [it.code, it]));
  /** The question with the cells that raised it. */
  const ask = (code: string): ReactNode => {
    const question = questions.get(code);
    if (!question) return undefined;
    const examples = question.examples.map((it) => `“${it}”`).join(', ');
    return examples ? `${question.text} For example ${examples}.` : question.text;
  };
  const rest = questions.get('nothing_chosen');
  return (
    <div className="nx-stack">
      {rest && <Notice tone="warn" title={rest.text} />}
      {hasColumn('day') ? (
        <>
          {(questions.has('date_order') || found.mapping.date_order) && (
            <SelectField<'day_first' | 'month_first'>
              label="Order of the date"
              hint={ask('date_order') ?? 'Found from the first lines.'}
              placeholder="Choose the order"
              value={mapping.date_order ?? found.mapping.date_order ?? ''}
              onChange={(date_order) => onChange({ date_order })}
              options={[
                { value: 'day_first', label: 'The day comes first: 31/12/2026' },
                { value: 'month_first', label: 'The month comes first: 12/31/2026' },
              ]}
            />
          )}
          <SelectField<string>
            label="Time zone of times without a zone"
            value={mapping.time_zone ?? 'UTC'}
            onChange={(time_zone) => onChange({ time_zone })}
            options={zones().map((zone) => ({ value: zone, label: zone }))}
          />
        </>
      ) : (
        <TextField
          label="Day for all lines"
          type="date"
          hint={ask('day')}
          value={mapping.day_for_all ?? ''}
          onChange={(day) => onChange({ day_for_all: day || null })}
        />
      )}
      {(questions.has('decimal_mark') || mapping.decimal_mark) && (
        <SelectField<'point' | 'comma'>
          label="Numbers"
          hint={ask('decimal_mark')}
          placeholder="Choose how to read them"
          value={mapping.decimal_mark ?? ''}
          onChange={(decimal_mark) => onChange({ decimal_mark })}
          options={[
            { value: 'point', label: 'A point for decimals: 1,234.56' },
            { value: 'comma', label: 'A comma for decimals: 1.234,56' },
          ]}
        />
      )}
      {!hasColumn('task') && (
        <TextField
          label="Task for all lines"
          optional
          hint={ask('task')}
          value={mapping.task_for_all ?? ''}
          onChange={(name) => onChange({ task_for_all: name.trim() ? name : null })}
        />
      )}
      {!hasColumn('model') && (
        <TextField
          label="Model for all lines"
          optional
          hint={ask('model')}
          value={mapping.model_for_all ?? ''}
          onChange={(name) => onChange({ model_for_all: name.trim() ? name : null })}
        />
      )}
      {!hasColumn('output_tokens') && <OutputRule {...props} hint={ask('output')} />}
      {(hasColumn('cached_input_tokens') || hasColumn('cache_write_tokens')) && (
        <CheckboxField
          label="The cached tokens come on top of the input tokens"
          hint={ask('cached')}
          checked={mapping.cached_is_extra ?? false}
          onChange={(cached_is_extra) => onChange({ cached_is_extra })}
        />
      )}
      {hasColumn('spend') && !hasColumn('currency') && (
        <CurrencyRule {...props} hint={ask('currency')} />
      )}
      {!hasColumn('spend') && <p>{ask('spend')}</p>}
    </div>
  );
}

function OutputRule(props: {
  mapping: Mapping;
  onChange: (changes: Partial<Mapping>) => void;
  hint: ReactNode;
}) {
  const [text, setText] = useState(String(props.mapping.output_percent ?? ''));
  const wrong = text.trim() !== '' && !/^\d{1,4}(\.\d{1,2})?$/.test(text.trim());
  return (
    <NumberField
      label="Assumed output"
      optional
      unit="% of the input tokens"
      hint={props.hint}
      error={wrong ? 'Enter a number from 0 to 9999, such as 25.' : null}
      value={text}
      onChange={(next) => {
        setText(next);
        const value = next.trim();
        if (value === '') props.onChange({ output_percent: null });
        else if (/^\d{1,4}(\.\d{1,2})?$/.test(value)) props.onChange({ output_percent: value });
      }}
    />
  );
}

function CurrencyRule(props: {
  mapping: Mapping;
  onChange: (changes: Partial<Mapping>) => void;
  hint: ReactNode;
}) {
  const [code, setCode] = useState(props.mapping.currency ?? '');
  return (
    <TextField
      label="Currency of the spend"
      hint={props.hint ?? 'The code of three letters, such as USD, EUR or INR.'}
      maxLength={3}
      value={code}
      onChange={(next) => {
        const letters = next.trim().toUpperCase();
        setCode(letters);
        props.onChange({ currency: /^[A-Z]{3}$/.test(letters) ? letters : null });
      }}
    />
  );
}

/** What was understood, with the text of the file below it when the two look different. */
function understood(
  line: Line,
  value: string | null,
  source: string | null | undefined,
): ReactNode {
  // A line that does not count has no values, so its row shows what stands in the file.
  if (line.problem && value === null) return source || 'no data';
  const shown = value ?? 'no data';
  if (!source || source === shown) return shown;
  return (
    <>
      {shown}
      <br />
      <span className="nx-hint">{source}</span>
    </>
  );
}

const number = (value: string | null): string | null => (value === null ? null : whole(value));

const LINE_COLUMNS: Array<Column<Line>> = [
  { id: 'line', header: 'Line', cell: (it) => formatNumber(it.line), minWidth: 4, grow: 0 },
  { id: 'problem', header: 'Does not count', minWidth: 10, cell: (it) => it.problem ?? '' },
  {
    id: 'day',
    header: 'Day',
    minWidth: 8,
    cell: (it) => understood(it, dayOf(it), it.cells.day),
  },
  { id: 'task', header: 'Task', minWidth: 8, cell: (it) => understood(it, it.task, it.cells.task) },
  {
    id: 'model',
    header: 'Model',
    minWidth: 8,
    cell: (it) => understood(it, it.model, it.cells.model),
  },
  {
    id: 'requests',
    header: 'Requests',
    align: 'end',
    minWidth: 6,
    cell: (it) => understood(it, number(it.requests), it.cells.requests),
  },
  {
    id: 'input',
    header: 'Input tokens',
    align: 'end',
    minWidth: 7,
    cell: (it) => understood(it, number(it.input_tokens), it.cells.input_tokens),
  },
  {
    id: 'output',
    header: 'Output tokens',
    align: 'end',
    minWidth: 8,
    cell: (it) =>
      it.output_assumed
        ? `${whole(it.output_tokens)}, assumed`
        : understood(it, number(it.output_tokens), it.cells.output_tokens),
  },
  {
    id: 'spend',
    header: 'Spend',
    align: 'end',
    minWidth: 8,
    cell: (it) => understood(it, it.spend, it.cells.spend),
  },
];

function dayOf(line: Line): string | null {
  if (line.day === null) return null;
  if (line.time === null) return formatDate(line.day);
  return `${line.time.slice(0, 16).replace('T', ' ')} UTC`;
}
