import { Button, formatBytes, Progress } from '@nexgile/ui';
import type { BackupState } from '../../../../preload/contract';
import { backups } from './backups';

type Step = NonNullable<BackupState['work']>;

const LABELS: Record<Step['step'], string> = {
  saving: 'Saving the backup',
  checking: 'Checking the whole backup. Nothing is written',
  restoring: 'Restoring into a new workspace',
  opening: 'Opening the workspace',
};

/** What goes on now, how far it is, and a way to stop it. */
export function Work({ work }: { work: Step }) {
  const { step, progress, waitingFor } = work;
  return (
    <div className="nx-stack">
      <div role="status">
        <Progress
          label={LABELS[step]}
          {...(progress && progress.total > 0
            ? {
                value: progress.done / progress.total,
                detail: `${formatBytes(progress.done)} of ${formatBytes(progress.total)}`,
              }
            : {})}
        />
        {waitingFor && (
          <p>
            <span dir="auto">{waitingFor}</span> The restored workspace opens as soon as that is
            over.
          </p>
        )}
      </div>
      <div>
        <Button onClick={() => void backups()?.cancel()}>Stop</Button>
      </div>
    </div>
  );
}
