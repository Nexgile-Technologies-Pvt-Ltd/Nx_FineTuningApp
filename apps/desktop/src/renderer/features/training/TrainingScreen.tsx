/** What was trained for one model line. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  formatNumber,
  JobStatusLabel,
  Load,
  PageHeader,
  plural,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useUnusual } from './advice';
import {
  ENDED,
  type Launch,
  type Run,
  type RunState,
  type Search,
  placeOf,
  useRefresh,
} from './data';
import { WithLine } from './WithLine';
import './training.css';

/** One word for all candidates: the state of the ones that still need time comes first. */
const ORDER: readonly RunState[] = [
  'running',
  'queued',
  'paused',
  'failed',
  'succeeded',
  'cancelled',
];

function States({ runs }: { runs: readonly Run[] }) {
  return (
    <span className="tr-states">
      {ORDER.map((state) => {
        const count = runs.filter((run) => run.state === state).length;
        if (count === 0) return null;
        return (
          <span key={state}>
            {runs.length > 1 && `${count} `}
            <JobStatusLabel state={state} />
          </span>
        );
      })}
    </span>
  );
}

const launchColumns: ReadonlyArray<Column<Launch>> = [
  { id: 'name', header: 'Name', cell: (it) => it.name, minWidth: 12, grow: 2 },
  {
    id: 'models',
    header: 'Candidates',
    cell: (it) => it.runs.map((run) => run.model_name).join(', '),
    minWidth: 12,
    grow: 3,
  },
  { id: 'state', header: 'State', cell: (it) => <States runs={it.runs} />, minWidth: 9 },
  { id: 'created', header: 'Started', cell: (it) => formatDateTime(it.created_at), minWidth: 9 },
];

const runColumns: ReadonlyArray<Column<Run>> = [
  { id: 'name', header: 'Name', cell: (it) => it.name, minWidth: 14, grow: 3 },
  {
    id: 'why',
    header: 'From',
    cell: (it) =>
      it.parent_run_id
        ? 'A checkpoint of another run'
        : it.repeats_run_id
          ? 'The run file of another run'
          : 'A run file',
    minWidth: 9,
  },
  { id: 'state', header: 'State', cell: (it) => <JobStatusLabel state={it.state} />, minWidth: 8 },
  { id: 'created', header: 'Started', cell: (it) => formatDateTime(it.created_at), minWidth: 9 },
];

const searchColumns: ReadonlyArray<Column<Search>> = [
  { id: 'name', header: 'Name', cell: (it) => it.name, minWidth: 12, grow: 2 },
  { id: 'model', header: 'Base model', cell: (it) => it.model_name, minWidth: 10, grow: 2 },
  {
    id: 'trials',
    header: 'Trials',
    cell: (it) => `${formatNumber(it.trials)} of ${formatNumber(it.most_trials)}`,
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'loss',
    header: 'Lowest loss',
    cell: (it) => formatNumber(it.best_loss, { maximumFractionDigits: 4 }),
    align: 'end',
    minWidth: 6,
  },
  { id: 'state', header: 'State', cell: (it) => <JobStatusLabel state={it.state} />, minWidth: 8 },
  { id: 'created', header: 'Started', cell: (it) => formatDateTime(it.created_at), minWidth: 9 },
];

function FromFile(props: { projectId: string; lineId: string; onCancel: () => void }) {
  const navigate = useNavigate();
  const unusual = useUnusual();
  const form = useForm({
    initial: { run_file: '' },
    validate: ({ run_file }) => ({
      run_file: run_file.trim() ? null : 'Paste the text of a run file.',
    }),
    onSubmit: async ({ run_file }) => {
      try {
        const run = await unwrap(
          engine.POST('/api/v1/training/runs/from-file', {
            body: {
              project_id: props.projectId,
              line_id: props.lineId,
              run_file,
              confirmed_unusual: unusual.confirmed,
            },
          }),
        );
        await navigate(`/training/runs/${run.id}`);
      } catch (error) {
        unusual.notice(error);
        throw error;
      }
    },
  });
  return (
    <Form form={form} submitLabel="Start run" onCancel={props.onCancel}>
      <TextAreaField
        label="Run file"
        hint="The text under “Run file” on the page of a run. The run starts at once, with the checks for memory, licence and budget."
        rows={14}
        spellCheck={false}
        {...form.field('run_file')}
      />
      {unusual.question}
    </Form>
  );
}

export function TrainingScreen(props: ScreenProps) {
  return (
    <WithLine path="/training" screen={props}>
      {(projectId, lineId) => <TrainingOfLine projectId={projectId} lineId={lineId} />}
    </WithLine>
  );
}

function TrainingOfLine({ projectId, lineId }: { projectId: string; lineId: string }) {
  const navigate = useNavigate();
  const [pasting, setPasting] = useState(false);
  const found = useRequest(
    async (signal) => {
      const params = { query: { line_id: lineId } };
      const [launches, runs, searches] = await Promise.all([
        unwrap(engine.GET('/api/v1/training/launches', { params, signal })),
        unwrap(engine.GET('/api/v1/training/runs', { params, signal })),
        unwrap(engine.GET('/api/v1/training/searches', { params, signal })),
      ]);
      return { launches, searches, single: runs.filter((run) => run.launch_id === null) };
    },
    [lineId],
  );
  const active =
    found.status === 'ready' &&
    [
      ...found.data.launches.flatMap((it) => it.runs),
      ...found.data.single,
      ...found.data.searches,
    ].some((it) => !ENDED.has(it.state));
  useRefresh(active, () => found.status === 'ready' && found.reload());
  const start = (
    <Button
      variant="primary"
      icon="add"
      onClick={() => void navigate(`/training/new?${placeOf(projectId, lineId)}`)}
    >
      New training
    </Button>
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Training"
        actions={
          <>
            <Button icon="document" onClick={() => setPasting(true)}>
              Start from a run file
            </Button>
            <Button
              icon="search"
              onClick={() => void navigate(`/training/searches/new?${placeOf(projectId, lineId)}`)}
            >
              Search for good settings
            </Button>
            <Button
              icon="document"
              onClick={() => void navigate(`/training/scripts?${placeOf(projectId, lineId)}`)}
            >
              Custom scripts
            </Button>
            <Button
              icon="check"
              onClick={() => void navigate(`/training/graders?${placeOf(projectId, lineId)}`)}
            >
              Test the graders
            </Button>
            <Button
              icon="settings"
              onClick={() => void navigate(`/training/tools?${placeOf(projectId, lineId)}`)}
            >
              Simulated tools
            </Button>
            {start}
          </>
        }
      >
        Base models that learn from your data, one to five at a time.
      </PageHeader>
      <Load
        state={found}
        loadingLabel="Loading the runs"
        isEmpty={(data) => data.launches.length + data.single.length + data.searches.length === 0}
        whenEmpty={
          <EmptyState title="Nothing was trained yet" action={start}>
            Choose up to five base models and a frozen dataset version. The app says how much
            memory, time and money each one needs before it starts.
          </EmptyState>
        }
      >
        {({ launches, searches, single }) => (
          <div className="nx-stack">
            {launches.length > 0 && (
              <DataTable
                label="Launches"
                columns={launchColumns}
                rows={launches}
                rowId={(it) => it.id}
                onOpenRow={(it) => void navigate(`/training/launches/${it.id}`)}
              />
            )}
            {searches.length > 0 && (
              <>
                <h2>Searches for good settings</h2>
                <DataTable
                  label="Searches"
                  columns={searchColumns}
                  rows={searches}
                  rowId={(it) => it.id}
                  onOpenRow={(it) => void navigate(`/training/searches/${it.id}`)}
                />
              </>
            )}
            {single.length > 0 && (
              <>
                <h2>{plural(single.length, 'single run', 'single runs')}</h2>
                <DataTable
                  label="Single runs"
                  columns={runColumns}
                  rows={single}
                  rowId={(it) => it.id}
                  onOpenRow={(it) => void navigate(`/training/runs/${it.id}`)}
                />
              </>
            )}
          </div>
        )}
      </Load>
      <Dialog
        open={pasting}
        title="Start from a run file"
        size="large"
        onClose={() => setPasting(false)}
      >
        <FromFile projectId={projectId} lineId={lineId} onCancel={() => setPasting(false)} />
      </Dialog>
    </div>
  );
}
