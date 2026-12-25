/** Backups of the open workspace. Shown on the settings screen, in the app only. */
import { Button, Card, Dialog, ErrorState, formatBytes, formatDateTime, Notice } from '@nexgile/ui';
import { useState } from 'react';
import type { BackupState } from '../../../../preload/contract';
import { Locked } from '../organisation/Organisation';
import { useManaged } from '../organisation/managed';
import { MakeForm, ScheduleForm } from './BackupForms';
import { backups, useBackups } from './backups';
import { ModelList } from './ModelList';
import { Work } from './Work';

export function BackupCard() {
  const state = useBackups();
  const bridge = backups();
  const place = useManaged()('BackupFolder');
  const [asking, setAsking] = useState<'make' | 'schedule' | null>(null);
  if (!bridge || !state?.workspace) return null;
  const { work, problem, schedule, workspace } = state;
  const close = () => setAsking(null);
  const busy = work
    ? 'Wait until this one is done.'
    : place?.value === ''
      ? 'Your organisation has set no place for backups that works.'
      : null;
  return (
    <Card title="Backup">
      <div className="nx-stack">
        <p>
          A backup is one encrypted file with everything in “
          <span dir="auto">{workspace.name}</span>
          ”. You can restore it on any computer with Windows, macOS or Linux, under{' '}
          <a href="#/desktop/workspaces">Workspaces</a>.
        </p>
        {place && <Locked setting={place} />}
        <Last state={state} />
        {work && <Work work={work} />}
        {problem && <ErrorState problem={problem} compact />}
        {schedule && (
          <p>
            The app makes a backup {schedule.every === 'day' ? 'every day' : 'every 7 days'} in the
            folder “<span dir="auto">{schedule.folder}</span>”, and keeps the last three.
          </p>
        )}
        {schedule?.problem && <ErrorState problem={schedule.problem} compact />}
        <div className="nx-row">
          <Button variant="primary" blockedReason={busy} onClick={() => setAsking('make')}>
            Make a backup now
          </Button>
          <Button
            blockedReason={
              busy ??
              (state.canSchedule
                ? null
                : 'This computer has no safe place for the password. Set up GNOME Keyring or KWallet, then start the app again.')
            }
            onClick={() => setAsking('schedule')}
          >
            {schedule ? 'Change the regular backups' : 'Make backups regularly'}
          </Button>
          {schedule && (
            <Button onClick={() => void bridge.schedule(null, null)}>Stop regular backups</Button>
          )}
        </div>
      </div>
      <Dialog open={asking === 'make'} title="Make a backup" onClose={close}>
        <MakeForm state={state} bridge={bridge} place={place} onDone={close} />
      </Dialog>
      <Dialog open={asking === 'schedule'} title="Make backups regularly" onClose={close}>
        <ScheduleForm state={state} bridge={bridge} place={place} onDone={close} />
      </Dialog>
    </Card>
  );
}

function Last({ state }: { state: BackupState }) {
  const { last, remind } = state;
  const text = last
    ? `Last backup: ${formatDateTime(last.at)}, “${last.name}”, ${formatBytes(last.bytes)}.`
    : 'There is no backup of this workspace yet.';
  return (
    <>
      {remind ? (
        <Notice
          tone="warn"
          title={last ? 'The last backup is more than 7 days old' : 'There is no backup yet'}
          action={
            <Button size="small" onClick={() => void backups()?.remindLater()}>
              Remind me in 7 days
            </Button>
          }
        >
          {last ? text : 'If this computer is lost, the workspace is lost with it.'}
        </Notice>
      ) : (
        <p dir="auto">{text}</p>
      )}
      {last && last.leftOut.length > 0 && (
        <div>
          <p>These base models are not in it:</p>
          <ModelList models={last.leftOut} />
        </div>
      )}
    </>
  );
}
