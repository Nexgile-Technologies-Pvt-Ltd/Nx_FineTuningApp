/** The eight stages of a line: a short row of steps, and the diagram with the reasons (WS-4). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { cx, formatDateTime, Icon, Load, type Loadable, useRequest } from '@nexgile/ui';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { type StageView, STATES, StateLabel } from './stages';

type PipelineView = Schemas['PipelineView'];

/** Every module that owns a stage. Their events mean that a stage may have changed. */
export const PIPELINE_TOPICS = [
  'jobs.changed',
  'projects',
  'sources',
  'curation',
  'datasets',
  'training',
  'evaluation',
  'registry',
  'serving',
  'monitoring',
];

export function usePipeline(lineId: string): Loadable<PipelineView> {
  const pipeline = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}/pipeline', {
          params: { path: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
  useLiveReload(PIPELINE_TOPICS, pipeline.reload);
  return pipeline;
}

/** Where the line is, in one row. Each step leads to the screen of its stage. */
export function StageTracker({ pipeline }: { pipeline: Loadable<PipelineView> }) {
  if (pipeline.status !== 'ready') return null;
  const { stages, reached } = pipeline.data;
  return (
    <ol className="projects-tracker" aria-label="Steps">
      {stages.map((one) => {
        const look = STATES[one.state];
        const content = (
          <>
            <span className={cx('projects-step-state', `nx-tone-${look.tone}`)}>
              <Icon name={look.icon} />
            </span>
            <span>
              {one.number}. {one.title}
            </span>
            <span className="nx-hint">{look.words}</span>
          </>
        );
        return (
          <li key={one.stage} aria-current={one.stage === reached ? 'step' : undefined}>
            {one.screen_path ? <Link to={one.screen_path}>{content}</Link> : <div>{content}</div>}
          </li>
        );
      })}
    </ol>
  );
}

export function PipelineDiagram({ pipeline }: { pipeline: Loadable<PipelineView> }) {
  return (
    <Load state={pipeline} loadingLabel="Asking each part how far it is">
      {({ stages, reached }) => (
        <div className="projects-diagram-box">
          <div className="projects-diagram">
            <ol aria-label="Pipeline">
              {stages.map((one) => (
                <Stage key={one.stage} stage={one} isReached={one.stage === reached} />
              ))}
            </ol>
            <p className="projects-arrow-back">
              <span>From 8 back to 1: </span>changed documents, drift or a failed test
            </p>
            <p className="projects-arrow-gate">
              <span>From 5 back to 3: </span>fails the gate
              <i aria-hidden="true" />
            </p>
            <p className="projects-arrow-test">
              <span>From 4 to 5: </span>test
            </p>
          </div>
        </div>
      )}
    </Load>
  );
}

function Stage({ stage, isReached }: { stage: StageView; isReached: boolean }) {
  const look = STATES[stage.state];
  return (
    <li
      aria-current={isReached ? 'step' : undefined}
      className={cx(
        `projects-stage-${stage.number}`,
        isReached && 'projects-stage-reached',
        stage.state === 'not_available' && 'projects-stage-off',
      )}
    >
      <h3>
        {stage.screen_path ? (
          <Link to={stage.screen_path}>
            {stage.number}. {stage.title}
          </Link>
        ) : (
          `${stage.number}. ${stage.title}`
        )}
      </h3>
      <StateLabel look={look} />
      <p dir="auto">{stage.reason}</p>
      {stage.next_step && <p dir="auto">{stage.next_step}</p>}
      {stage.active_runs.length > 0 && (
        <ul aria-label="Running now">
          {stage.active_runs.map((run) => (
            <li key={run.run_id}>
              <bdi>{run.name}</bdi>
              {run.started_at && (
                <span className="nx-hint"> since {formatDateTime(run.started_at)}</span>
              )}
            </li>
          ))}
        </ul>
      )}
      {stage.changed_at && (
        <p className="nx-hint">Last change: {formatDateTime(stage.changed_at)}</p>
      )}
    </li>
  );
}
