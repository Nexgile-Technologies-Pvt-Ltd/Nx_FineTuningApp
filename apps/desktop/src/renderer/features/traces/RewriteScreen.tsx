import {
  Button,
  Card,
  ErrorState,
  formatDateTime,
  formatMoney,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  Progress,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import { loadRewrite, type Rewrite, stopRewrite } from './answers';
import { useModelName } from './models';
import { NotWrittenList, RunLabel, writtenInWords } from './opinionWords';
import { address, NoProject, projectOf } from './project';

const EVERY_MS = 1000;

/** A teacher that writes better answers: how far it is, and what came of it. */
export function RewriteScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const rewriteId = props.params['rewriteId'] ?? '';
  const state = useRequest((signal) => loadRewrite(rewriteId, signal), [rewriteId]);
  const isRunning = state.status === 'ready' && state.data.state === 'running';
  const { reload } = state;
  useEffect(() => {
    if (!isRunning) return undefined;
    const timer = setInterval(reload, EVERY_MS);
    return () => clearInterval(timer);
  }, [isRunning, reload]);
  if (!projectId) return <NoProject />;
  return (
    <div className="nx-stack">
      <Load state={state} loadingLabel="Loading what the teacher wrote">
        {(run) => <Run run={run} projectId={projectId} onChanged={reload} />}
      </Load>
    </div>
  );
}

function Run(props: { run: Rewrite; projectId: string; onChanged: () => void }) {
  const { run, projectId, onChanged } = props;
  const can = useRights();
  const modelName = useModelName(projectId);
  const [stopping, setStopping] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const isRunning = run.state === 'running';
  const written = run.outcomes.written ?? 0;

  async function stop() {
    setStopping(true);
    setProblem(null);
    try {
      await stopRewrite(run.id);
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    }
    setStopping(false);
  }

  return (
    <>
      <PageHeader
        title={`Better answers by ${modelName(run.teacher_id)}`}
        trail={<Link to={address('/review', projectId)}>Review of answers</Link>}
        actions={
          isRunning &&
          can('build', projectId) && (
            <Button busy={stopping} onClick={() => void stop()}>
              Stop
            </Button>
          )
        }
      >
        The first answers stay as they are. The new ones wait in the review until a person accepts
        them.
      </PageHeader>
      {problem && <ErrorState problem={problem} compact />}
      {run.problem && (
        <Notice tone={run.state === 'failed' ? 'bad' : 'warn'} title={run.problem}>
          {run.next_step}
        </Notice>
      )}
      <Card title="What came of it">
        <p>
          <RunLabel state={run.state} /> {writtenInWords(run.outcomes)}
        </p>
        {isRunning && (
          <Progress
            label="Requests"
            value={run.total > 0 ? run.done / run.total : null}
            detail={`${formatNumber(run.done)} of ${formatNumber(run.total)}`}
          />
        )}
        <NotWrittenList outcomes={run.outcomes} />
        {written > 0 && (
          <p>
            <Link to={address('/review', projectId)}>
              {written === 1 ? 'Look at the new answer' : 'Look at the new answers'}
            </Link>
          </p>
        )}
      </Card>
      <Card title="About it">
        <KeyValueList
          items={[
            { label: 'Requests', value: formatNumber(run.total) },
            { label: 'Teacher', value: modelName(run.teacher_id) },
            { label: 'Judge', value: run.judge_id ? modelName(run.judge_id) : 'None' },
            { label: 'What you wanted', value: run.wishes || 'Nothing special' },
            {
              label: 'Cost',
              value:
                run.cost_micros === null ? 'Not known' : formatMoney(run.cost_micros, run.currency),
            },
            { label: 'Started', value: `${formatDateTime(run.made_at)} by ${run.made_by}` },
            ...(run.done_at ? [{ label: 'Ended', value: formatDateTime(run.done_at) }] : []),
          ]}
        />
      </Card>
    </>
  );
}
