import { Button, ErrorState, formatNumber, Notice, type Problem, Progress } from '@nexgile/ui';
import type { Run } from './requests';

/** Shows slow work while it runs, and why it stopped when it did not finish. */
export function RunNotice(props: {
  run: Run | null;
  problem: Problem | null;
  /** What it does: "Looking for personal data". */
  label: string;
  onStop: () => void;
}) {
  const { run, problem, label, onStop } = props;
  return (
    <>
      {problem && <ErrorState problem={problem} compact />}
      {run?.state === 'running' && (
        <div className="cur-run">
          <Progress
            label={label}
            value={run.total > 0 ? run.done / run.total : null}
            detail={
              run.total > 0
                ? `${formatNumber(run.done)} of ${formatNumber(run.total)} documents`
                : 'Making a list of the documents'
            }
          />
          <Button size="small" onClick={onStop}>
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
