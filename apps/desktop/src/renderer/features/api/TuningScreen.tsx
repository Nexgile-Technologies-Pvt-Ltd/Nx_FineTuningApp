/** Tuning jobs that scripts send in the format of OpenAI, and what a person chooses for them (INT-6). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  Load,
  Notice,
  type Problem,
  SelectField,
  StatusLabel,
  type Tone,
  Toolbar,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import { ApiFrame } from './ApiFrame';
import { TuningForm } from './TuningForm';

type Overview = Schemas['TuningOverview'];
type Job = Schemas['TuningJobSummary'];

const LOOK_EVERY = 5000;
const ENDED = ['succeeded', 'failed', 'cancelled'];
const STATES: Record<string, { tone: Tone; words: string }> = {
  validating_files: { tone: 'info', words: 'Reads the files' },
  queued: { tone: 'info', words: 'Gets ready' },
  running: { tone: 'info', words: 'Trains' },
  paused: { tone: 'quiet', words: 'Paused' },
  succeeded: { tone: 'good', words: 'Done' },
  failed: { tone: 'bad', words: 'Failed' },
  cancelled: { tone: 'quiet', words: 'Stopped' },
};

export function TuningScreen(props: ScreenProps) {
  const projectId = props.projectId ?? props.query.get('project');
  return (
    <ApiFrame active="/api/tuning">
      <p>
        Do you have scripts that tune models at OpenAI? They can tune here: give them another
        address, a key of this app and, if you like, the same name of the model. The rules of the
        app stay the same: a person approves the data, and the finished model is a candidate, never
        a release.
      </p>
      {projectId ? (
        <Lines projectId={projectId} wanted={props.query.get('line')} />
      ) : (
        <EmptyState title="No project is open">
          A tuning job belongs to a model line of a project. Open a project first, then come back.
        </EmptyState>
      )}
    </ApiFrame>
  );
}

function Lines({ projectId, wanted }: { projectId: string; wanted: string | null }) {
  const navigate = useNavigate();
  const lines = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/lines', {
          params: { query: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  return (
    <Load
      state={lines}
      loadingLabel="Loading model lines"
      isEmpty={(list) => list.length === 0}
      whenEmpty={
        <EmptyState title="This project has no model line yet">
          Create a model line in the project first. Each one has an address of its own for scripts.
        </EmptyState>
      }
    >
      {(list) => {
        const line = list.find((it) => it.id === wanted) ?? list[0];
        if (!line) return null;
        return (
          <>
            {list.length > 1 && (
              <Toolbar label="Model line">
                <SelectField
                  label="Model line"
                  value={line.id}
                  options={list.map((it) => ({ value: it.id, label: it.name }))}
                  onChange={(id) => navigate(`/api/tuning?project=${projectId}&line=${id}`)}
                />
              </Toolbar>
            )}
            <Line key={line.id} projectId={projectId} lineId={line.id} />
          </>
        );
      }}
    </Load>
  );
}

function Line({ projectId, lineId }: { projectId: string; lineId: string }) {
  const mayBuild = useRights()('build', projectId);
  const page = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/api/lines/{line_id}/tuning', {
          params: { path: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
  // A script asks at any time, and nobody should have to load the page again to see it.
  const reload = useRef(page.reload);
  reload.current = page.reload;
  useEffect(() => {
    const timer = setInterval(() => reload.current(), LOOK_EVERY);
    return () => clearInterval(timer);
  }, []);
  return (
    <Load state={page} loadingLabel="Loading the tuning jobs">
      {(now) => (
        <>
          <AddressCard overview={now} />
          <Card title="What a script cannot say">
            <div className="nx-stack">
              {now.settings.missing.length > 0 && (
                <Notice tone="warn" title="No job can start yet">
                  Still missing: {now.settings.missing.join(', ')}.
                </Notice>
              )}
              <TuningForm
                projectId={projectId}
                settings={now.settings}
                mayChange={mayBuild}
                onSaved={page.reload}
              />
            </div>
          </Card>
          <JobsCard lineId={lineId} jobs={now.jobs} mayBuild={mayBuild} onChanged={page.reload} />
        </>
      )}
    </Load>
  );
}

function AddressCard({ overview }: { overview: Overview }) {
  const address = overview.address ?? `${window.location.origin}/api/v1${overview.settings.path}`;
  return (
    <Card title="Address for your script">
      <div className="nx-stack">
        {!overview.is_on && (
          <Notice tone="warn" title="Scripts get no answer now">
            The API of the app is off. <Link to="/api">Turn it on and make a key</Link>.
          </Notice>
        )}
        <CodeView
          label="Address and key for a script"
          text={`OPENAI_BASE_URL=${address}\nOPENAI_API_KEY=your key of this app`}
        />
        <p>
          Set both where the script runs. Nothing else in the script has to change.{' '}
          <Link to="/api/guide/openai.md">The guide says what is supported, and what is not</Link>.
        </p>
      </div>
    </Card>
  );
}

function JobsCard(props: {
  lineId: string;
  jobs: readonly Job[];
  mayBuild: boolean;
  onChanged: () => void;
}) {
  const { lineId, jobs, mayBuild, onChanged } = props;
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function goOn(job: Job) {
    setBusy(job.id);
    setProblem(null);
    try {
      const params = { path: { line_id: lineId, job_id: job.id } };
      await unwrap(engine.POST('/api/v1/api/lines/{line_id}/tuning/{job_id}/go-on', { params }));
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }

  return (
    <Card title="Jobs of scripts">
      <div className="nx-stack">
        {problem && <ErrorState problem={problem} compact />}
        <DataTable
          label="Jobs of scripts"
          layout="fit"
          rows={jobs}
          rowId={(job) => job.id}
          whenEmpty={
            <EmptyState title="No job yet">
              As soon as a script sends one, it shows up here by itself.
            </EmptyState>
          }
          columns={[
            {
              id: 'model',
              header: 'Model in the script',
              cell: (job) =>
                job.model === job.model_id ? job.model : `${job.model}: ${job.model_id}`,
              grow: 2,
            },
            { id: 'made', header: 'Sent', cell: (job) => formatDateTime(job.created_at), grow: 1 },
            { id: 'state', header: 'State', cell: (job) => <State job={job} />, grow: 1 },
            { id: 'next', header: 'What happens now', cell: (job) => <Next job={job} />, grow: 3 },
            {
              id: 'go',
              header: 'Go on',
              cell: (job) =>
                mayBuild &&
                job.waits_for && (
                  <Button
                    size="small"
                    busy={busy === job.id}
                    aria-label={`Look again whether the job for ${job.model} can go on`}
                    onClick={() => goOn(job)}
                  >
                    Look again
                  </Button>
                ),
            },
          ]}
        />
      </div>
    </Card>
  );
}

function State({ job }: { job: Job }) {
  const waits = job.waits_for && !ENDED.includes(job.status);
  const state = waits
    ? { tone: 'warn' as const, words: 'Waits for you' }
    : (STATES[job.status] ?? { tone: 'quiet' as const, words: job.status });
  return <StatusLabel tone={state.tone}>{state.words}</StatusLabel>;
}

/** What waits, what went wrong, or where the result is. */
function Next({ job }: { job: Job }) {
  if (job.problem) return job.problem;
  if (job.version_id)
    return <Link to={`/registry/versions/${job.version_id}`}>A new candidate, open it</Link>;
  if (job.waits_for)
    return (
      <>
        {job.waits_for} {job.next_step} {job.place && <Link to={job.place}>Open the page</Link>}
      </>
    );
  if (job.run_id) return <Link to={`/training/runs/${job.run_id}`}>Open the training run</Link>;
  return 'The app goes on by itself.';
}
