/** The runs of a version: how far they are, what they cost, and why one stopped. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatDuration,
  formatMoney,
  formatNumber,
  JobStatusLabel,
  KeyValueList,
  Load,
  Notice,
  plural,
  Progress,
  SidePanel,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';
import { type Run, useAction } from './api';
import { RUN_KIND, RUN_RESULT } from './labels';

const POLL_MS = 2000;

const isActive = (run: Run) => run.state === 'queued' || run.state === 'running';

function Failures({ run }: { run: Run }) {
  const failures = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/runs/{run_id}/failures', {
          params: { path: { run_id: run.id } },
          signal,
        }),
      ),
    [run.id],
  );
  return (
    <Load state={failures} loadingLabel="Loading what failed">
      {(found) => (
        <ul className="ds-trail">
          {found.map((failure) => (
            <li key={failure.target}>
              <code className="ds-digest">{failure.target}</code>
              <p>{failure.reason}</p>
            </li>
          ))}
          {run.failed > found.length && (
            <li>And {formatNumber(run.failed - found.length)} more.</li>
          )}
        </ul>
      )}
    </Load>
  );
}

function RunCard({ run, onChanged }: { run: Run; onChanged: () => void }) {
  const action = useAction();
  const [cancelling, setCancelling] = useState(false);
  const [failures, setFailures] = useState(false);
  const path = { params: { path: { run_id: run.id } } };
  const words = RUN_RESULT[run.kind];
  const act = (change: () => Promise<unknown>, said: string) =>
    void action.run(async () => {
      await change();
      announce(said);
      onChanged();
    });

  return (
    <li className="nx-stack ds-run">
      <div className="nx-row">
        <JobStatusLabel state={run.state} />
        <strong>{RUN_KIND[run.kind]}</strong>
        <span>
          {run.model_id ? `with ${run.model_id}` : 'without a model'},{' '}
          {formatDateTime(run.created_at)}
        </span>
      </div>
      <Progress
        label="Done so far"
        value={run.total === 0 ? null : run.done / run.total}
        detail={`${formatNumber(run.done)} of ${plural(run.total, words.step, words.steps)}`}
      />
      {run.reason && (
        <Notice tone={run.state === 'failed' ? 'bad' : 'warn'} title={run.reason}>
          {run.next_step}
        </Notice>
      )}
      <KeyValueList
        items={[
          { label: words.made, value: formatNumber(run.made) },
          ...(words.empty ? [{ label: words.empty, value: formatNumber(run.empty) }] : []),
          { label: 'Failed', value: formatNumber(run.failed) },
          {
            label: 'Tokens',
            value: `${formatNumber(run.input_tokens)} in, ${formatNumber(run.output_tokens)} out`,
          },
          {
            label: 'Cost',
            value:
              run.currency === null
                ? 'no data'
                : `${formatMoney(run.cost_micros, run.currency)}${
                    run.unpriced_calls > 0
                      ? `, without ${plural(run.unpriced_calls, 'call', 'calls')} of unknown price`
                      : ''
                  }`,
          },
          ...(isActive(run)
            ? [
                {
                  label: 'Time left, about',
                  value:
                    run.seconds_left === null ? 'not known yet' : formatDuration(run.seconds_left),
                },
              ]
            : []),
        ]}
      />
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        {isActive(run) && (
          <Button
            busy={action.busy}
            onClick={() =>
              act(
                () => unwrap(engine.POST('/api/v1/datasets/runs/{run_id}/pause', path)),
                'The run is paused.',
              )
            }
          >
            Pause
          </Button>
        )}
        {(run.state === 'paused' || run.state === 'failed') && (
          <Button
            variant="primary"
            busy={action.busy}
            onClick={() =>
              act(
                () => unwrap(engine.POST('/api/v1/datasets/runs/{run_id}/resume', path)),
                'The run goes on.',
              )
            }
          >
            Go on
          </Button>
        )}
        {(isActive(run) || run.state === 'paused' || run.state === 'failed') && (
          <Button onClick={() => setCancelling(true)}>Cancel run</Button>
        )}
        {run.failed > 0 && <Button onClick={() => setFailures(true)}>Show what failed</Button>}
      </div>
      <ConfirmDialog
        open={cancelling}
        title="Cancel this run?"
        confirmLabel="Cancel run"
        onClose={() => setCancelling(false)}
        onConfirm={async () => {
          await unwrap(engine.POST('/api/v1/datasets/runs/{run_id}/cancel', path));
          onChanged();
        }}
      >
        <p>It cannot go on after that. What it has done so far stays.</p>
      </ConfirmDialog>
      <SidePanel open={failures} title="What failed" onClose={() => setFailures(false)}>
        <Failures run={run} />
      </SidePanel>
    </li>
  );
}

export function RunsPanel(props: {
  versionId: string;
  kinds: ReadonlyArray<Run['kind']>;
  /** Called when a run ends, because the rows are then different. */
  onEnded: () => void;
}) {
  const { versionId, kinds, onEnded } = props;
  const runs = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/runs', {
          params: { path: { version_id: versionId } },
          signal,
        }),
      ),
    [versionId],
  );
  const reload = runs.status === 'ready' ? runs.reload : null;
  const active = runs.status === 'ready' && runs.data.some(isActive);
  useEffect(() => {
    if (!active || !reload) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [active, reload]);
  const was = useRef(false);
  useEffect(() => {
    if (was.current && !active) {
      announce('The run has stopped.');
      onEnded();
    }
    was.current = active;
  }, [active, onEnded]);

  return (
    <Load
      state={runs}
      loadingLabel="Loading the runs"
      isEmpty={(all) => !all.some((run) => kinds.includes(run.kind))}
      whenEmpty={<EmptyState title="No runs yet" />}
    >
      {(all) => (
        <ul className="ds-trail" aria-label="Runs">
          {all
            .filter((run) => kinds.includes(run.kind))
            .map((run) => (
              <RunCard key={run.id} run={run} onChanged={() => reload?.()} />
            ))}
        </ul>
      )}
    </Load>
  );
}
