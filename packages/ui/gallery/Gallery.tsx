import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';

import { ChartCorners, ChartKinds } from './Charts';
import { ComparisonExamples } from './Comparisons';
import { LayerExamples } from './Layers';
import { TimelineExample } from './Timeline';
import { ListScreen } from './examples/ListScreen';
import { sampleRow, sampleRows, wait, type SampleRow } from './data';
import {
  Button,
  Card,
  CheckboxField,
  CodeView,
  ConfirmDialog,
  DataTable,
  Dialog,
  DiffView,
  EmptyState,
  EndsSoon,
  ErrorState,
  FileDrop,
  Form,
  formatNumber,
  Icon,
  IconButton,
  iconNames,
  JobStatusLabel,
  PlaceLabel,
  KeyValueList,
  Load,
  LoadingState,
  MenuButton,
  Notice,
  NumberField,
  PageHeader,
  Pager,
  parseNumber,
  Progress,
  RadioField,
  Refusal,
  SampleDataNotice,
  SearchField,
  SelectField,
  SidePanel,
  StatusLabel,
  Tabs,
  TextAreaField,
  TextField,
  Toolbar,
  useForm,
  useIndexedRows,
  useRequest,
  type Column,
  type JobState,
  type Problem,
} from '../src';

/** In "long" mode every text is three times as long, as some languages are. */
const LongText = createContext(false);

function useText(): (text: string) => string {
  const long = useContext(LongText);
  return useCallback((text) => (long ? `${text} ${text} ${text}` : text), [long]);
}

function Example(props: { name: string; children: ReactNode }) {
  return (
    <div className="g-example">
      <h3>{props.name}</h3>
      {props.children}
    </div>
  );
}

function Buttons() {
  const t = useText();
  const [presses, setPresses] = useState(0);
  return (
    <>
      <Example name="Kinds">
        <div className="nx-row">
          <Button variant="primary" onClick={() => setPresses((n) => n + 1)}>
            {t('Create project')}
          </Button>
          <Button onClick={() => setPresses((n) => n + 1)}>{t('Change limit')}</Button>
          <Button variant="quiet" icon="download">
            {t('Export')}
          </Button>
          <Button variant="danger" icon="trash">
            {t('Delete model line')}
          </Button>
          <Button size="small" icon="refresh">
            {t('Refresh')}
          </Button>
          <IconButton icon="close" label="Close" />
        </div>
        <p role="status">Pressed {presses} times</p>
      </Example>
      <Example name="A menu of actions">
        <div className="nx-row">
          <MenuButton
            label={t('More actions')}
            items={[
              { label: t('Rename'), icon: 'edit', onSelect: () => setPresses((n) => n + 1) },
              {
                label: t('Archive'),
                onSelect: () => setPresses((n) => n + 100),
                blockedReason: t('This model line is live. Stop its release first.'),
              },
              { label: t('Copy the ID'), icon: 'copy', onSelect: () => setPresses((n) => n + 1) },
            ]}
          />
        </div>
      </Example>
      <Example name="Busy, and blocked with a reason">
        <div className="nx-row">
          <Button variant="primary" busy>
            {t('Saving')}
          </Button>
          <Button
            variant="primary"
            blockedReason={t('The test set has 40 cases. The gate needs 200. Add cases first.')}
          >
            {t('Release')}
          </Button>
        </div>
      </Example>
    </>
  );
}

function Fields() {
  const t = useText();
  const [text, setText] = useState('Claims');
  const [number, setNumber] = useState('2048');
  const [choice, setChoice] = useState<'a' | 'b' | 'c'>('a');
  const [checked, setChecked] = useState(true);
  return (
    <div className="g-two">
      <TextField
        label={t('Name')}
        hint={t('Shown in every list.')}
        value={text}
        onChange={setText}
      />
      <TextField
        label={t('Cost centre')}
        optional
        value=""
        onChange={() => undefined}
        placeholder="CC-0000"
      />
      <TextField
        label={t('Name with a mistake')}
        value="Claims"
        onChange={() => undefined}
        error={t('There is a line with this name already. Try “Claims 2”.')}
      />
      <NumberField
        label={t('Length limit')}
        unit="tokens"
        value={number}
        onChange={setNumber}
        error={parseNumber(number) === null ? 'Enter a number.' : null}
      />
      <TextAreaField label={t('Task')} value={text} onChange={setText} />
      <SelectField
        label={t('Base model')}
        value={choice}
        onChange={setChoice}
        options={[
          { value: 'a', label: t('Sample model A') },
          { value: 'b', label: t('Sample model B') },
          { value: 'c', label: 'Sample model C', blockedReason: 'needs 24 GB' },
        ]}
      />
      <RadioField
        label={t('Period')}
        value={choice}
        onChange={setChoice}
        options={[
          { value: 'a', label: t('Week') },
          { value: 'b', label: t('Month'), hint: t('From the first to the last day.') },
          { value: 'c', label: t('Quarter'), blockedReason: t('There is no data yet.') },
        ]}
      />
      <div className="nx-stack">
        <CheckboxField
          label={t('Include test traffic')}
          hint={t('Left out unless you choose it.')}
          checked={checked}
          onChange={setChecked}
        />
        <CheckboxField label={t('Some of them')} mixed checked={false} onChange={() => undefined} />
        <CheckboxField
          label={t('I have read the terms')}
          error={t('Read the terms first, then tick this box.')}
          checked={false}
          onChange={() => undefined}
        />
        <SearchField label="Search" placeholder={t('Search')} value="" onChange={() => undefined} />
      </div>
    </div>
  );
}

function SampleForm(props: { onDone: (text: string) => void; onCancel?: () => void }) {
  const t = useText();
  const form = useForm({
    initial: { name: '', budget: '', agree: false },
    validate: (values) => ({
      name: values.name.trim() ? null : 'Enter a name.',
      budget:
        values.budget === '' || (parseNumber(values.budget) ?? -1) > 0
          ? null
          : 'Enter a number above 0.',
    }),
    onSubmit: async (values) => {
      await wait(500);
      if (values.name.trim().toLowerCase() === 'claims') {
        const refusal: Problem = {
          code: 'projects.name_taken',
          detail: 'There is a project with this name already.',
          next_step: 'Choose another name.',
          errors: { name: 'There is a project “Claims” already. Try “Claims 2”.' },
        };
        throw refusal;
      }
      if (values.name.trim().toLowerCase() === 'fail') {
        const failure: Problem = {
          code: 'core.disk_full',
          detail: 'The disk is full, so the project was not saved.',
          next_step: 'Free some space, then press the button again. Your text is still here.',
        };
        throw failure;
      }
      props.onDone(values.name.trim());
    },
  });
  return (
    <Form form={form} submitLabel={t('Create project')} onCancel={props.onCancel}>
      <TextField
        label={t('Project name')}
        hint={t('“Claims” is refused and “fail” breaks, to show both.')}
        {...form.field('name')}
      />
      <NumberField label={t('Budget')} unit="USD" optional {...form.field('budget')} />
      <CheckboxField label={t('Start with an example')} {...form.check('agree')} />
    </Form>
  );
}

function Forms() {
  const [done, setDone] = useState('');
  return (
    <Card title="New project">
      <SampleForm onDone={setDone} />
      <p role="status">{done && `Created “${done}”.`}</p>
    </Card>
  );
}

function Dialogs() {
  const t = useText();
  const [open, setOpen] = useState<'form' | 'panel' | 'confirm' | 'delete' | null>(null);
  const [message, setMessage] = useState('');
  const close = () => setOpen(null);
  return (
    <>
      <div className="nx-row">
        <Button onClick={() => setOpen('form')}>{t('Open a dialog with a form')}</Button>
        <Button onClick={() => setOpen('panel')}>{t('Open a side panel')}</Button>
        <Button onClick={() => setOpen('confirm')}>{t('Ask for confirmation')}</Button>
        <Button variant="danger" onClick={() => setOpen('delete')}>
          {t('Delete something')}
        </Button>
      </div>
      <p role="status">{message}</p>
      <Dialog open={open === 'form'} title={t('New project')} onClose={close}>
        <SampleForm
          onCancel={close}
          onDone={(name) => {
            setMessage(`Created “${name}”.`);
            close();
          }}
        />
      </Dialog>
      <SidePanel open={open === 'panel'} title={t('Rows behind this mark')} onClose={close}>
        <DataTable
          label="Rows behind this mark"
          columns={COLUMNS}
          rows={FEW}
          rowId={(row) => row.id}
        />
      </SidePanel>
      <ConfirmDialog
        open={open === 'confirm'}
        title={t('Archive the model line “Sample”?')}
        confirmLabel={t('Archive')}
        onConfirm={() => wait(300)}
        onClose={close}
      >
        <p>{t('It becomes read-only. You can restore it at any time.')}</p>
      </ConfirmDialog>
      <ConfirmDialog
        open={open === 'delete'}
        danger
        title={t('Delete the model line “Sample”?')}
        confirmLabel={t('Delete for good')}
        typeToConfirm="Sample"
        onConfirm={() => {
          setMessage('Deleted “Sample”.');
        }}
        onClose={close}
      >
        <p>{t('3 dataset versions and 2 runs are deleted. This cannot be undone.')}</p>
      </ConfirmDialog>
    </>
  );
}

const COLUMNS: Array<Column<SampleRow>> = [
  {
    id: 'question',
    header: 'Question',
    cell: (row) => row.question,
    minWidth: 14,
    grow: 3,
    sortValue: (row) => row.question,
  },
  { id: 'category', header: 'Category', cell: (row) => row.category, sortValue: (r) => r.category },
  {
    id: 'state',
    header: 'State',
    cell: (row) => (
      <StatusLabel
        tone={row.state === 'approved' ? 'good' : row.state === 'waiting' ? 'warn' : 'bad'}
      >
        {row.state}
      </StatusLabel>
    ),
  },
  {
    id: 'tokens',
    header: 'Tokens',
    cell: (row) => formatNumber(row.tokens),
    align: 'end',
    minWidth: 7,
    sortValue: (row) => row.tokens,
  },
];
const FEW = sampleRows(5);
const HUNDRED_THOUSAND = 100_000;

function Tables() {
  const t = useText();
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [rows, setRows] = useState(() => sampleRows(40));
  const [opened, setOpened] = useState('');
  const [page, setPage] = useState(0);
  const [requests, setRequests] = useState(0);
  const big = useIndexedRows<SampleRow>(
    HUNDRED_THOUSAND,
    async ({ start, limit, signal }) => {
      setRequests((n) => n + 1);
      await wait(120, signal);
      return Array.from({ length: Math.min(limit, HUNDRED_THOUSAND - start) }, (_, i) =>
        sampleRow(start + i),
      );
    },
    [],
  );
  const columns = useMemo(
    () => COLUMNS.map((column) => ({ ...column, header: t(column.header) })),
    [t],
  );
  return (
    <>
      <Example name="100,000 rows. Only the visible ones are loaded and drawn">
        <DataTable
          label="Large sample table"
          columns={columns}
          rows={big}
          rowId={(row) => row.id}
          onOpenRow={(row) => setOpened(row.question)}
          maxHeight="22rem"
        />
        <p role="status" data-testid="opened">
          {opened && `Opened: ${opened}`}
        </p>
        <p>
          Requests so far: <span data-testid="requests">{requests}</span>
        </p>
      </Example>
      <Example name="Selection stays with its items when the list changes">
        <div className="nx-row">
          <Button
            size="small"
            onClick={() => setRows((old) => [sampleRow(1000 + old.length), ...old])}
          >
            Add a row at the top
          </Button>
          <Button size="small" onClick={() => setRows((old) => old.slice(1))}>
            Remove the first row
          </Button>
        </div>
        <DataTable
          label="Sample table with selection"
          columns={columns}
          rows={rows}
          rowId={(row) => row.id}
          selected={selected}
          onSelectedChange={setSelected}
          selectionActions={<Button size="small">{t('Approve')}</Button>}
          maxHeight="16rem"
        />
      </Example>
      <Example name="A short list that wraps, read page by page">
        <DataTable
          label="Short sample table"
          layout="fit"
          columns={columns}
          rows={rows.slice(page * 5, page * 5 + 5)}
          rowId={(row) => row.id}
        />
        <Pager
          label="Short sample table"
          from={page * 5 + 1}
          to={Math.min(rows.length, page * 5 + 5)}
          total={rows.length}
          onFirst={page > 0 ? () => setPage(0) : null}
          onPrevious={page > 0 ? () => setPage(page - 1) : null}
          onNext={(page + 1) * 5 < rows.length ? () => setPage(page + 1) : null}
        />
      </Example>
      <Example name="Nothing in it">
        <div className="g-box">
          <DataTable
            label="Empty sample table"
            columns={columns}
            rows={[]}
            rowId={(row: SampleRow) => row.id}
            whenEmpty={
              <EmptyState
                title={t('No model lines yet')}
                action={<Button variant="primary">{t('Create model line')}</Button>}
              >
                {t('A model line holds everything for one capability, such as claims triage.')}
              </EmptyState>
            }
          />
        </div>
      </Example>
    </>
  );
}

const IN_A_MOMENT = new Date(Date.now() + 5.5 * 60_000).toISOString();

const PROBLEM: Problem = {
  code: 'sources.folder_missing',
  detail: 'The folder “Claims 2026” cannot be found.',
  next_step: 'Check that the drive is connected, or choose another folder.',
};

function RequestDemo() {
  const [mode, setMode] = useState<'data' | 'slow' | 'error' | 'empty'>('data');
  const state = useRequest(
    async (signal) => {
      await wait(mode === 'slow' ? 30_000 : 300, signal);
      if (mode === 'error') throw PROBLEM;
      return mode === 'empty' ? [] : FEW;
    },
    [mode],
  );
  return (
    <>
      <RadioField
        inline
        label="What the request does"
        value={mode}
        onChange={setMode}
        options={[
          { value: 'data', label: 'Answers' },
          { value: 'slow', label: 'Takes 30 seconds' },
          { value: 'error', label: 'Fails' },
          { value: 'empty', label: 'Returns nothing' },
        ]}
      />
      <div className="g-box" data-testid="request">
        <Load
          state={state}
          loadingLabel="Loading sample questions"
          isEmpty={(rows) => rows.length === 0}
          whenEmpty={<EmptyState title="No questions yet" />}
        >
          {(rows) => (
            <DataTable
              label="Loaded questions"
              layout="fit"
              columns={COLUMNS}
              rows={rows}
              rowId={(row) => row.id}
            />
          )}
        </Load>
      </div>
    </>
  );
}

const LONG_AGO = Date.now() - 31_000;

function States() {
  const t = useText();
  return (
    <>
      <Example name="A real request in each state">
        <RequestDemo />
      </Example>
      <div className="g-two">
        <Example name="Empty">
          <div className="g-box">
            <EmptyState
              title={t('No runs yet')}
              action={<Button variant="primary">{t('Start a run')}</Button>}
            >
              {t('A run trains one base model on one dataset version.')}
            </EmptyState>
          </div>
        </Example>
        <Example name="Loading">
          <div className="g-box">
            <LoadingState label={t('Loading runs')} />
          </div>
        </Example>
        <Example name="Loading for more than 30 seconds">
          <div className="g-box">
            <LoadingState label={t('Loading runs')} since={LONG_AGO} onCancel={() => undefined} />
          </div>
        </Example>
        <Example name="Failed">
          <div className="g-box">
            <ErrorState
              problem={{ ...PROBLEM, detail: t(PROBLEM.detail), next_step: t(PROBLEM.next_step) }}
              onRetry={() => undefined}
            />
          </div>
        </Example>
      </div>
      <Example name="Failed, inside a form or a dialog">
        <ErrorState problem={PROBLEM} compact />
      </Example>
      <Example name="Notes">
        <div className="nx-stack">
          <SampleDataNotice />
          <Notice tone="info" title={t('Training runs on your GPU server.')} />
          <Notice
            tone="bad"
            title={t('The connection to the server is lost.')}
            action={<Button size="small">{t('Connect again')}</Button>}
          >
            {t('The run goes on. The last values are 4 minutes old.')}
          </Notice>
          <Notice tone="good" title={t('The backup is complete.')} />
          <EndsSoon
            what={t('Your session')}
            at={IN_A_MOMENT}
            warnMinutes={10}
            action={<Button size="small">{t('Stay signed in')}</Button>}
          >
            {t('Save your work, or sign in again.')}
          </EndsSoon>
        </div>
      </Example>
      <Example name="Refusal: the rule, the number and the next step">
        <Refusal
          title={t('This model cannot be released yet')}
          rule={t('Every slice must reach 90% at the lower end of its interval.')}
          because={t('Spanish claims could be as low as 84.9%, from 60 cases.')}
          nextStep={t('Add Spanish examples to the dataset, then train again.')}
          action={<Button>{t('Open the Spanish cases')}</Button>}
        />
      </Example>
    </>
  );
}

const JOB_STATES: JobState[] = ['queued', 'running', 'paused', 'succeeded', 'failed', 'cancelled'];

function StatusLabels() {
  const t = useText();
  return (
    <>
      <Example name="Job states">
        <div className="nx-row">
          {JOB_STATES.map((state) => (
            <JobStatusLabel key={state} state={state} />
          ))}
        </div>
      </Example>
      <Example name="Your own states. Always a symbol and a word">
        <div className="nx-row">
          <StatusLabel tone="good">{t('Live')}</StatusLabel>
          <StatusLabel tone="warn">{t('Needs attention')}</StatusLabel>
          <StatusLabel tone="bad">{t('Gate failed')}</StatusLabel>
          <StatusLabel tone="info">{t('In review')}</StatusLabel>
          <StatusLabel tone="quiet" icon="stateOff">
            {t('Not available')}
          </StatusLabel>
          <StatusLabel tone="warn" icon="stateStale">
            {t('Out of date')}
          </StatusLabel>
        </div>
      </Example>
      <Example name="Works without a connection, or not">
        <div className="nx-row">
          <PlaceLabel local />
          <PlaceLabel local={false} />
        </div>
      </Example>
      <Example name="Progress">
        <div className="g-two">
          <Progress label={t('Reading files')} value={0.42} detail="1,680 of 4,000 files" />
          <Progress label={t('Looking for a GPU')} />
        </div>
      </Example>
    </>
  );
}

function Files() {
  const t = useText();
  const [names, setNames] = useState<string[]>([]);
  return (
    <div className="g-two">
      <FileDrop
        label={t('Documents')}
        accept={['.pdf', '.docx', '.txt']}
        maxBytes={50_000_000}
        onFiles={(files) => setNames(files.map((file) => file.name))}
      >
        <p role="status">{names.length > 0 && `Added: ${names.join(', ')}`}</p>
      </FileDrop>
      <FileDrop
        label={t('Backup file')}
        multiple={false}
        onFiles={() => undefined}
        blockedReason={t('A job is running. Wait until it ends.')}
      />
    </div>
  );
}

const BEFORE = `format: nx.run/v1
base_model: sample/model-a
method: lora
rank: 16
alpha: 32
epochs: 3
learning_rate: 0.0002
seed: 7
precision: 4bit
target: local
`;
const AFTER = BEFORE.replace('rank: 16', 'rank: 32').replace(
  'epochs: 3\n',
  'epochs: 2\nwarmup: 50\n',
);

function Code() {
  return (
    <div className="g-two">
      <CodeView
        label="Sample run file"
        text={`${BEFORE}# <script>alert("text stays text")</script>\n`}
      />
      <DiffView
        label="Sample run file, changes"
        before={BEFORE}
        after={AFTER}
        beforeLabel="run 1"
        afterLabel="run 2"
        context={1}
      />
    </div>
  );
}

function PageParts() {
  const t = useText();
  const [tab, setTab] = useState<'runs' | 'versions' | 'tests'>('runs');
  return (
    <div className="nx-stack">
      <PageHeader
        title={t('Sample: Claims triage')}
        trail={<a href="#page-parts">{t('Claims')}</a>}
        actions={
          <>
            <Button>{t('Archive')}</Button>
            <Button variant="primary">{t('Start a run')}</Button>
          </>
        }
      >
        {t('Sort a claim into one of six queues and say why.')}
      </PageHeader>
      <Toolbar label="Sample filters">
        <SearchField
          label="Search runs"
          placeholder="Search runs"
          value=""
          onChange={() => undefined}
        />
        <TextField label={t('From')} type="date" value="2026-12-01" onChange={() => undefined} />
      </Toolbar>
      <Card title={t('Details')} actions={<Button size="small">{t('Edit')}</Button>}>
        <KeyValueList
          items={[
            { label: t('Owner'), value: 'Sample Owner' },
            { label: t('Business unit'), value: 'Sample Insurance' },
            { label: t('Budget'), value: 'no data' },
          ]}
        />
      </Card>
      <Tabs
        label="Parts of the model line"
        active={tab}
        onChange={setTab}
        tabs={[
          { id: 'runs', label: t('Runs'), note: '12' },
          { id: 'versions', label: t('Versions'), note: '3' },
          { id: 'tests', label: t('Tests') },
        ]}
      >
        <p>{t(`The ${tab} of this line.`)}</p>
      </Tabs>
    </div>
  );
}

function Icons() {
  return (
    <ul className="g-icons">
      {iconNames.map((name) => (
        <li key={name}>
          <Icon name={name} />
          <code>{name}</code>
        </li>
      ))}
    </ul>
  );
}

const SECTIONS: Array<{ id: string; title: string; note: string; Body: () => ReactNode }> = [
  {
    id: 'buttons',
    title: 'Buttons',
    note: 'A verb and a thing: “Create project”. Never “OK”.',
    Body: Buttons,
  },
  {
    id: 'fields',
    title: 'Fields',
    note: 'The label is above, help is always visible, and an error says how to put it right.',
    Body: Fields,
  },
  {
    id: 'forms',
    title: 'Forms',
    note: 'The focus goes to the first wrong field. What you typed is never lost.',
    Body: Forms,
  },
  {
    id: 'dialogs',
    title: 'Dialogs and side panels',
    note: 'Escape closes them, and asks first when something is not saved.',
    Body: Dialogs,
  },
  {
    id: 'tables',
    title: 'Tables',
    note: 'Arrow keys move, Enter opens, Space selects.',
    Body: Tables,
  },
  {
    id: 'states',
    title: 'Empty, loading, error and refusal',
    note: 'Every screen has all of them.',
    Body: States,
  },
  {
    id: 'status',
    title: 'Status labels and progress',
    note: 'The colour only repeats what the symbol and the word say.',
    Body: StatusLabels,
  },
  { id: 'files', title: 'Files', note: 'Drop them or press the button.', Body: Files },
  {
    id: 'code',
    title: 'Code and differences',
    note: 'Text from a document is only ever text.',
    Body: Code,
  },
  { id: 'page-parts', title: 'Page parts', note: 'The frame of a normal screen.', Body: PageParts },
  {
    id: 'charts',
    title: 'Charts',
    note: 'Each one states its finding and opens the rows behind every mark.',
    Body: ChartKinds,
  },
  {
    id: 'timeline',
    title: 'Several measures on one time axis',
    note: 'Drag over a stretch to zoom in, or use the buttons. The mark of a change opens it.',
    Body: TimelineExample,
  },
  {
    id: 'comparisons',
    title: 'Precisions, and a student with its teacher',
    note: 'Both compare answers to the same cases, and both refuse other ones.',
    Body: ComparisonExamples,
  },
  {
    id: 'layers',
    title: 'What an adapter changed',
    note: 'For experts. The limits of the chart stand below it, and in every export.',
    Body: LayerExamples,
  },
  {
    id: 'chart-corners',
    title: 'Charts with difficult data',
    note: 'Nothing, one value, gaps, one huge value, and a sample that is too small.',
    Body: ChartCorners,
  },
  { id: 'icons', title: 'Icons', note: 'Always with words.', Body: Icons },
  {
    id: 'list-screen',
    title: 'Example: a list screen',
    note: 'Copy gallery/examples/ListScreen.tsx to start your own.',
    Body: ListScreen,
  },
];

type Theme = 'system' | 'light' | 'dark';
type Setting = 'system' | 'on';

function readParam<T extends string>(name: string, allowed: readonly T[], fallback: T): T {
  const value = new URLSearchParams(location.search).get(name);
  return allowed.includes(value as T) ? (value as T) : fallback;
}

export function Gallery() {
  const [theme, setTheme] = useState<Theme>(() =>
    readParam('theme', ['system', 'light', 'dark'], 'system'),
  );
  const [contrast, setContrast] = useState<Setting>(() =>
    readParam('contrast', ['system', 'on'], 'system'),
  );
  const [motion, setMotion] = useState<Setting>(() =>
    readParam('motion', ['system', 'on'], 'system'),
  );
  const [long, setLong] = useState(() => readParam('long', ['off', 'on'], 'off') === 'on');
  const [rtl, setRtl] = useState(false);
  const only = new URLSearchParams(location.search).get('only');

  useEffect(() => {
    const { dataset } = document.documentElement;
    if (theme === 'system') delete dataset['theme'];
    else dataset['theme'] = theme;
    if (contrast === 'on') dataset['contrast'] = 'more';
    else delete dataset['contrast'];
    if (motion === 'on') dataset['motion'] = 'less';
    else delete dataset['motion'];
    document.documentElement.dir = rtl ? 'rtl' : 'ltr';
  }, [theme, contrast, motion, rtl]);

  const sections = SECTIONS.filter((section) => !only || section.id === only);
  return (
    <LongText value={long}>
      <div className="g-frame">
        <nav className="g-menu" aria-label="Components">
          {SECTIONS.map((section) => (
            <a key={section.id} href={`#${section.id}`}>
              {section.title}
            </a>
          ))}
        </nav>
        <main className="g-main">
          <PageHeader title="Component gallery">
            Every shared component in every state. All names and numbers are made up.
          </PageHeader>
          <Toolbar label="How to show the gallery">
            <SelectField
              label="Theme"
              value={theme}
              onChange={setTheme}
              options={[
                { value: 'system', label: 'As the system' },
                { value: 'light', label: 'Light' },
                { value: 'dark', label: 'Dark' },
              ]}
            />
            <CheckboxField label="Text three times as long" checked={long} onChange={setLong} />
            <CheckboxField label="Right to left" checked={rtl} onChange={setRtl} />
            <CheckboxField
              label="More contrast"
              checked={contrast === 'on'}
              onChange={(on) => setContrast(on ? 'on' : 'system')}
            />
            <CheckboxField
              label="Less motion"
              checked={motion === 'on'}
              onChange={(on) => setMotion(on ? 'on' : 'system')}
            />
          </Toolbar>
          {sections.map(({ id, title, note, Body }) => (
            <section key={id} id={id} className="g-section" aria-labelledby={`${id}-title`}>
              <div>
                <h2 id={`${id}-title`}>{title}</h2>
                <p className="nx-page-head-note">{note}</p>
              </div>
              <Body />
            </section>
          ))}
        </main>
      </div>
    </LongText>
  );
}
