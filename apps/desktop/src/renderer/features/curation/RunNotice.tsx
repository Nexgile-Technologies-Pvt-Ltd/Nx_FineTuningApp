import { Button, ErrorState, formatNumber, Notice, type Problem, Progress } from '@nexgile/ui';
import { isActive, type Run } from './requests';

/** Shows slow work while it runs, and why it stopped when it did not finish. */
export function RunNotice(props: {
  run: Run | null;
  problem: Problem | null;
  /** What it does: "Looking for personal data". */
  label: string;
  onTell: (what: 'cancel' | 'resume') => void;
}) {
  const { run, problem, label, onTell } = props;
  return (
    <>
      {problem && <ErrorState problem={problem} compact />}
      {isActive(run) && (
        <div className="cur-run">
          <Progress
            label={run.state === 'paused' ? `${label}: paused` : label}
            value={run.total > 0 ? run.done / run.total : null}
            detail={detailOf(run)}
          />
          {run.state === 'paused' && (
            <Button size="small" onClick={() => onTell('resume')}>
              Go on
            </Button>
          )}
          <Button size="small" onClick={() => onTell('cancel')}>
            Stop
          </Button>
        </div>
      )}
      {run?.state === 'failed' && (
        <Notice tone="bad" title={run.error ?? 'It did not finish.'}>
          {run.error_next_step}
        </Notice>
      )}
      {run?.state === 'cancelled' && (
        <Notice tone="warn" title="You stopped this.">
          {`${formatNumber(run.done)} of ${formatNumber(run.total)} documents are done and stay done.`}
        </Notice>
      )}
    </>
  );
}

function detailOf(run: Run): string {
  if (run.state === 'queued') return 'Waits for other work to finish';
  if (run.total === 0) return 'Making a list of the documents';
  return `${formatNumber(run.done)} of ${formatNumber(run.total)} documents`;
}
