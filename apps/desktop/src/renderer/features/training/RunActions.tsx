/** Pause, resume, cancel, repeat and fork a run. */
import { unwrap } from '@nexgile/api-client';
import { Button, ConfirmDialog, ErrorState } from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { ENDED, type Run, useAction } from './data';

export function RunActions(props: { run: Run; onChanged: () => void }) {
  const { run, onChanged } = props;
  const navigate = useNavigate();
  const action = useAction();
  const [asking, setAsking] = useState(false);
  const path = { params: { path: { run_id: run.id } } };
  const canResume = run.state === 'paused' || run.state === 'failed';
  return (
    <>
      {action.problem && <ErrorState problem={action.problem} compact />}
      {run.state === 'running' && (
        <Button
          icon="pause"
          busy={action.busy}
          onClick={() =>
            void action.run(async () => {
              await unwrap(engine.POST('/api/v1/training/runs/{run_id}/pause', path));
              onChanged();
            })
          }
        >
          Pause run
        </Button>
      )}
      {!ENDED.has(run.state) && (
        <Button icon="close" onClick={() => setAsking(true)}>
          Cancel run
        </Button>
      )}
      {(ENDED.has(run.state) || run.state === 'paused') && (
        <Button icon="copy" onClick={() => void navigate(`/training/runs/${run.id}/fork`)}>
          Fork run
        </Button>
      )}
      {ENDED.has(run.state) && (
        <Button
          icon="refresh"
          busy={action.busy}
          onClick={() =>
            void action.run(async () => {
              const next = await unwrap(engine.POST('/api/v1/training/runs/{run_id}/repeat', path));
              await navigate(`/training/runs/${next.id}`);
            })
          }
        >
          Repeat run
        </Button>
      )}
      {canResume && (
        <Button
          variant="primary"
          icon="play"
          busy={action.busy}
          onClick={() =>
            void action.run(async () => {
              await unwrap(engine.POST('/api/v1/training/runs/{run_id}/resume', path));
              onChanged();
            })
          }
        >
          Resume run
        </Button>
      )}
      <ConfirmDialog
        open={asking}
        danger
        title={`Cancel the training of ${run.model_name}?`}
        confirmLabel="Cancel run"
        onClose={() => setAsking(false)}
        onConfirm={async () => {
          await unwrap(engine.POST('/api/v1/training/runs/{run_id}/cancel', path));
          onChanged();
        }}
      >
        <p>
          The run stops for good. Its best checkpoint so far is kept, and a fork can go on from
          there. To stop only for a while, pause it.
        </p>
      </ConfirmDialog>
    </>
  );
}
