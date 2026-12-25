/** Pause, resume, cancel, repeat and fork a run, and keep what a failed one has learned. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  ConfirmDialog,
  Dialog,
  ErrorState,
  Form,
  TextAreaField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { useFirstOpenPath } from '../../app/open-paths';
import { ENDED, placeOf, type Run, useAction } from './data';

export function RunActions(props: { run: Run; onChanged: () => void }) {
  const { run, onChanged } = props;
  const navigate = useNavigate();
  const action = useAction();
  const [asking, setAsking] = useState(false);
  const [keeping, setKeeping] = useState(false);
  const firstOpen = useFirstOpenPath();
  const path = { params: { path: { run_id: run.id } } };
  // A run that never began has nothing to go on from.
  // A trial of a search is paused, resumed and cancelled with its search.
  const isAlone = run.search_id === null;
  const canResume =
    isAlone && (run.state === 'paused' || (run.state === 'failed' && run.started_at !== null));
  const canKeep =
    // Every other run that succeeded is a version already.
    (run.state === 'failed' || run.state === 'cancelled' || (!isAlone && ENDED.has(run.state))) &&
    run.has_result &&
    run.version_id === null &&
    firstOpen('/registry/versions/:id') !== null;
  return (
    <>
      {action.problem && <ErrorState problem={action.problem} compact />}
      {isAlone && run.state === 'running' && (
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
      {isAlone && !ENDED.has(run.state) && (
        <Button icon="close" onClick={() => setAsking(true)}>
          Cancel run
        </Button>
      )}
      {/* A run that was paused before it began has no checkpoint to fork from, and the
          checkpoints of a custom script belong to the script. */}
      {!run.custom &&
        (ENDED.has(run.state) ||
          (isAlone && run.state === 'paused' && run.started_at !== null)) && (
          <Button icon="copy" onClick={() => void navigate(`/training/runs/${run.id}/fork`)}>
            Fork run
          </Button>
        )}
      {ENDED.has(run.state) && run.has_adapter && (
        <Button
          icon="arrowRight"
          onClick={() =>
            void navigate(
              `/training/new?${placeOf(run.project_id, run.line_id)}&start_run=${run.id}`,
            )
          }
        >
          Learn from preferences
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
      {run.version_id && firstOpen('/serving/chat') !== null && (
        <Button
          icon="play"
          onClick={() =>
            void navigate(`/serving/chat?version=${encodeURIComponent(run.version_id ?? '')}`)
          }
        >
          Try it in the test chat
        </Button>
      )}
      {run.version_id && firstOpen('/registry/versions/:id') !== null && (
        <Button
          icon="arrowRight"
          onClick={() => void navigate(`/registry/versions/${run.version_id ?? ''}`)}
        >
          Open the version
        </Button>
      )}
      {canKeep && (
        <Button icon="download" onClick={() => setKeeping(true)}>
          Keep this checkpoint as a version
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
      <Dialog
        open={keeping}
        title={`Keep the best checkpoint of ${run.model_name}`}
        onClose={() => setKeeping(false)}
      >
        <KeepForm
          isFinished={run.state === 'succeeded'}
          onCancel={() => setKeeping(false)}
          onSubmit={async (reason) => {
            const version = await unwrap(
              engine.POST('/api/v1/registry/runs/{run_id}/version', { ...path, body: { reason } }),
            );
            await navigate(`/registry/versions/${version.id}`);
          }}
        />
      </Dialog>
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

function KeepForm(props: {
  isFinished: boolean;
  onSubmit: (reason: string) => Promise<void>;
  onCancel: () => void;
}) {
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({ reason: reason.trim() ? null : 'Write a reason.' }),
    onSubmit: ({ reason }) => props.onSubmit(reason.trim()),
  });
  return (
    <Form form={form} submitLabel="Make a version" onCancel={props.onCancel}>
      <p>
        {props.isFinished
          ? 'A trial of a search does not become a version by itself. This one is made from its best checkpoint.'
          : 'This run did not finish. The version is made from its best checkpoint so far, and it is marked as the result of a run that did not finish.'}
      </p>
      <TextAreaField
        label="Reason"
        hint="One sentence. It is shown on the page of the version, and kept in the activity log."
        maxLength={2000}
        {...form.field('reason')}
      />
    </Form>
  );
}
