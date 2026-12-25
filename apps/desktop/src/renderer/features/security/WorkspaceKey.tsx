/** The key of the workspace: the way back in, and the recovery key (DSK-12). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  Dialog,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

type KeyStatus = Schemas['WorkspaceKeyStatus'];

function useKeyStatus() {
  const [version, setVersion] = useState(0);
  const state = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/workspace-key', { signal })),
    [version],
  );
  return { state, reload: () => setVersion((old) => old + 1) };
}

/**
 * Shown by the app frame in place of all screens, when the engine says `security.workspace_locked`.
 * `onSolved` is called as soon as the workspace is open.
 */
export function WorkspaceLockedScreen({ onSolved }: { onSolved: () => void }) {
  const { state } = useKeyStatus();
  return (
    <main className="app-start">
      <div className="nx-stack">
        <PageHeader title="Your workspace is locked">
          It is encrypted, so that nobody can read it on a lost or stolen computer. Nothing is lost,
          and nothing was changed.
        </PageHeader>
        <Load state={state} loadingLabel="Looking for the key">
          {(status) => <Way status={status} onSolved={onSolved} />}
        </Load>
      </div>
    </main>
  );
}

function Way({ status, onSolved }: { status: KeyStatus; onSolved: () => void }) {
  const reason = [status.detail, status.next_step].filter(Boolean).join(' ');
  switch (status.lock) {
    case 'store_locked':
      return <UnlockStore store={status.store} reason={reason} onSolved={onSolved} />;
    case 'needs_recovery_key':
      return <EnterRecoveryKey reason={status.detail ?? ''} onSolved={onSolved} />;
    case 'no_store':
      return (
        <>
          <Notice tone="warn" title="This computer has no safe place for the key.">
            {reason}
          </Notice>
          <Card title="Go on with a recovery key">
            <p>
              The app makes a recovery key for you. You enter it each time you start the app,
              because the app never saves a key where others can read it.
            </p>
            <MakeRecoveryKey button="Make a recovery key" onSaved={onSolved} />
          </Card>
        </>
      );
    case 'key_lost':
      return (
        <Notice
          tone="bad"
          title="The key of this workspace is not on this computer."
          action={<Button onClick={onSolved}>Look again</Button>}
        >
          {reason}
        </Notice>
      );
    default:
      return (
        <Notice
          tone="good"
          title="The workspace is open."
          action={<Button onClick={onSolved}>Go on</Button>}
        />
      );
  }
}

function UnlockStore(props: { store: string; reason: string; onSolved: () => void }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  async function unlock() {
    setBusy(true);
    setFailed(null);
    try {
      await unwrap(engine.POST('/api/v1/security/workspace-key/unlock-store'));
      props.onSolved();
    } catch (error) {
      setFailed(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Notice
      tone="warn"
      title={`The key is in ${props.store}, which is locked.`}
      action={
        <Button variant="primary" busy={busy} onClick={unlock}>
          Unlock the store
        </Button>
      }
    >
      <span role="status">{failed ?? props.reason}</span>
    </Notice>
  );
}

function EnterRecoveryKey({ reason, onSolved }: { reason: string; onSolved: () => void }) {
  const form = useForm({
    initial: { key: '' },
    validate: (values) => ({ key: values.key.trim() ? null : 'Enter the recovery key.' }),
    onSubmit: async (values) => {
      const body = { recovery_key: values.key };
      await unwrap(engine.POST('/api/v1/security/workspace-key/recover', { body }));
      onSolved();
    },
  });
  return (
    <Card title="Open it with the recovery key">
      <p>{reason}</p>
      <Form form={form} submitLabel="Open the workspace">
        <TextField
          label="Recovery key"
          hint="Nine groups of four letters and numbers. Small letters, spaces and missing dashes are fine."
          autoComplete="off"
          spellCheck={false}
          {...form.field('key')}
        />
      </Form>
    </Card>
  );
}

/** Shows a new key once, and lets it count only after the user has shown that a copy exists. */
function MakeRecoveryKey(props: { button: string; onSaved: () => void }) {
  const [made, setMade] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  async function make() {
    setBusy(true);
    setFailed(null);
    try {
      const answer = await unwrap(engine.POST('/api/v1/security/workspace-key/recovery-key'));
      setMade(answer.recovery_key);
    } catch (error) {
      setFailed(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Button busy={busy} onClick={make}>
        {props.button}
      </Button>
      {failed && <Notice tone="bad">{failed}</Notice>}
      <Dialog open={made !== null} title="Save your recovery key" onClose={() => setMade(null)}>
        {made && (
          <Confirm
            recoveryKey={made}
            onCancel={() => setMade(null)}
            onSaved={() => {
              setMade(null);
              props.onSaved();
            }}
          />
        )}
      </Dialog>
    </>
  );
}

function Confirm(props: { recoveryKey: string; onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { end: '' },
    validate: (values) => ({ end: values.end.trim() ? null : 'Type the last group of the key.' }),
    onSubmit: async (values) => {
      const body = { last_group: values.end };
      await unwrap(engine.POST('/api/v1/security/workspace-key/recovery-key/confirm', { body }));
      props.onSaved();
    },
  });
  return (
    <div className="nx-stack">
      <p>
        Print it, write it down, or put it into a password manager. Keep it away from this computer.
        The app shows it only now and cannot show it again.
      </p>
      <CodeView label="Recovery key" text={props.recoveryKey} />
      <Notice tone="warn">
        Whoever has this key and a copy of the workspace can read everything in it. If this computer
        is lost or its secret store is reset, nobody can open the workspace without this key, and
        neither can we.
      </Notice>
      <Form form={form} submitLabel="I have saved it" onCancel={props.onCancel}>
        <TextField
          label="Last group of the key"
          hint="Read it from your copy, not from the screen."
          autoComplete="off"
          spellCheck={false}
          {...form.field('end')}
        />
      </Form>
    </div>
  );
}

/** Part of "Passwords and keys". */
export function WorkspaceKeyCard() {
  const { state, reload } = useKeyStatus();
  return (
    <Card title="Key of this workspace">
      <Load state={state} loadingLabel="Looking for the key">
        {(status) => (
          <div className="nx-stack">
            {!status.recovery_key_made_at && (
              <Notice tone="warn" title="You have no recovery key yet.">
                The workspace is encrypted, and its key is only on this computer. If the computer is
                lost or its secret store is reset, a recovery key is the only way back to your work.
              </Notice>
            )}
            <KeyValueList
              items={[
                {
                  label: 'Where the key is',
                  value: status.key_is_saved
                    ? status.store
                    : 'Only in the memory of the app. You enter the recovery key at each start.',
                },
                {
                  label: 'Recovery key',
                  value: status.recovery_key_made_at
                    ? `Made on ${formatDateTime(status.recovery_key_made_at)}`
                    : 'None',
                },
              ]}
            />
            <div>
              <MakeRecoveryKey
                button={
                  status.recovery_key_made_at ? 'Replace the recovery key' : 'Make a recovery key'
                }
                onSaved={reload}
              />
            </div>
            {status.recovery_key_made_at && (
              <p className="nx-hint">
                A new key replaces the old one in this folder. An old backup of the folder still
                opens with the old key.
              </p>
            )}
          </div>
        )}
      </Load>
    </Card>
  );
}
