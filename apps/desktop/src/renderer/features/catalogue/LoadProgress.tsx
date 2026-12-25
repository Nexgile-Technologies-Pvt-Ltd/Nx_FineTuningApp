/** A download, a copy or a check that is under way, with what the user can do about it. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  formatBytes,
  formatDuration,
  Notice,
  type Problem,
  ErrorState,
  Progress,
  toProblem,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { ModelLoad } from './words';

const DOING: Record<ModelLoad['kind'], string> = {
  download: 'Loading',
  copy: 'Copying',
  check: 'Checking',
};

export const NO_SPACE = 'core.disk_full';
export const NO_ACCESS = 'catalogue.access_needed';

type Step = 'pause' | 'continue' | 'cancel';
const SAID: Record<Step, string> = {
  pause: 'paused',
  continue: 'goes on',
  cancel: 'cancelled',
};

export function useStep(onChanged: () => void) {
  const [busy, setBusy] = useState<Step | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function take(load: ModelLoad, step: Step) {
    setBusy(step);
    setProblem(null);
    const path = { params: { path: { load_id: load.id } } };
    try {
      if (step === 'pause') {
        await unwrap(engine.POST('/api/v1/catalogue/loads/{load_id}/pause', path));
      } else if (step === 'continue') {
        await unwrap(engine.POST('/api/v1/catalogue/loads/{load_id}/continue', path));
      } else {
        await unwrap(engine.POST('/api/v1/catalogue/loads/{load_id}/cancel', path));
      }
      announce(`${load.name}: ${SAID[step]}.`);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
      onChanged();
    }
  }
  return { busy, problem, take };
}

export function LoadProgress(props: { load: ModelLoad; onChanged: () => void }) {
  const { load, onChanged } = props;
  const { busy, problem, take } = useStep(onChanged);
  const waits = load.state === 'queued';
  const runs = load.state === 'running' || waits;
  const cancelWords =
    load.kind === 'check' ? 'Cancel the check' : 'Cancel and delete what was loaded';
  const detail = [
    `${formatBytes(load.done_bytes)} of ${formatBytes(load.total_bytes)}`,
    load.bytes_per_second ? `${formatBytes(load.bytes_per_second)} a second` : null,
    load.seconds_left ? `about ${formatDuration(load.seconds_left)} left` : null,
    load.is_cut_off ? 'the connection is away, the app tries again by itself' : null,
  ].filter(Boolean);
  return (
    <div className="nx-stack">
      {load.problem && load.state === 'failed' && (
        <Notice tone="bad" title={load.problem.detail}>
          {load.problem.next_step}
        </Notice>
      )}
      <Progress
        label={
          runs
            ? `${waits ? 'Waiting for other work' : DOING[load.kind]}: ${load.name}`
            : `${load.name}, ${load.state === 'paused' ? 'paused' : 'stopped'}`
        }
        value={load.total_bytes ? load.done_bytes / load.total_bytes : null}
        detail={detail.join(', ')}
      />
      <div className="nx-row">
        {runs && (
          <Button
            busy={busy === 'pause' || load.is_stopping}
            onClick={() => take(load, 'pause')}
            aria-label={`Pause “${load.name}”`}
          >
            Pause
          </Button>
        )}
        {!runs && (
          <Button
            variant="primary"
            busy={busy === 'continue'}
            onClick={() => take(load, 'continue')}
            aria-label={`Continue “${load.name}”`}
          >
            Continue
          </Button>
        )}
        <Button
          busy={busy === 'cancel'}
          onClick={() => take(load, 'cancel')}
          aria-label={`${cancelWords}: “${load.name}”`}
        >
          {cancelWords}
        </Button>
      </div>
      {problem && <ErrorState problem={problem} compact />}
    </div>
  );
}
