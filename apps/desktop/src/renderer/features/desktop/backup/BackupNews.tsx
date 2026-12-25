/** In the top bar: a reminder when the last backup is old, and what is left to do after a restore. */
import { Button, Dialog, Notice } from '@nexgile/ui';
import type { BackupState } from '../../../../preload/contract';
import { backups, useBackups } from './backups';
import { ModelList } from './ModelList';

const SETTINGS = '#/settings';

export function BackupNews() {
  const state = useBackups();
  if (!state) return null;
  return (
    <>
      {state.remind && !state.work && (
        <a href={SETTINGS}>{state.last ? 'The last backup is old' : 'No backup yet'}</a>
      )}
      {state.restored && <Restored restored={state.restored} name={state.workspace?.name ?? ''} />}
    </>
  );
}

function Restored(props: { restored: NonNullable<BackupState['restored']>; name: string }) {
  const { secrets, leftOut, needsRecoveryKey } = props.restored;
  const close = () => void backups()?.forget();
  const isDone = secrets.length === 0 && leftOut.length === 0 && !needsRecoveryKey;
  return (
    <Dialog
      open
      title="The backup was restored"
      onClose={close}
      footer={
        <Button variant="primary" onClick={close}>
          Continue
        </Button>
      }
    >
      <div className="nx-stack">
        <p>
          The workspace “<span dir="auto">{props.name}</span>” is open, with every dataset, run,
          version and log entry of the backup.
        </p>
        {isDone && <p>There is nothing left to do.</p>}
        {needsRecoveryKey && (
          <Notice tone="warn" title="Make a recovery key now">
            This computer has no safe place for the key of the workspace. Without a recovery key you
            cannot open it after the app was closed. Make one in the{' '}
            <a href={SETTINGS} onClick={close}>
              settings
            </a>
            .
          </Notice>
        )}
        {secrets.length > 0 && (
          <section>
            <h3>Enter these passwords and keys again</h3>
            <p>
              They were in the password store of the other computer, and a backup never holds them.
            </p>
            <ul>
              {secrets.map(({ label, route }) => (
                <li key={label}>
                  {route ? (
                    <a href={`#${route}`} onClick={close} dir="auto">
                      {label}
                    </a>
                  ) : (
                    <span dir="auto">{label}</span>
                  )}
                </li>
              ))}
            </ul>
          </section>
        )}
        {leftOut.length > 0 && (
          <section>
            <h3>These base models were not in the backup</h3>
            <ModelList models={leftOut} />
          </section>
        )}
      </div>
    </Dialog>
  );
}
