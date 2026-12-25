/** The version that runs, the next one, and the one before. Shown on the settings screen, in the app only. */
import {
  Button,
  Card,
  ErrorState,
  formatBytes,
  formatDateTime,
  Notice,
  Progress,
} from '@nexgile/ui';
import { useState } from 'react';
import type { FoundUpdate, UpdateState } from '../../../../preload/contract';
import { useAction } from '../workspaces/useAction';
import { AllowAddress } from './AllowAddress';
import { GoBack } from './GoBack';
import { UpdateSettingsForm } from './UpdateSettingsForm';
import { type Updates, updates, useUpdates } from './updates';

const BLOCKED: Record<NonNullable<UpdateState['blocked']>, string> = {
  organisation:
    'Your organisation has turned updates off in the app, because it installs new versions itself.',
  development: 'This is a development build. It changes with its source code and not with updates.',
  administrator:
    'The folder of the app belongs to an administrator of this computer, so an administrator has to install a new version. The app only says when there is one.',
  unsigned:
    'This is a test build without a signature, and macOS lets only a signed app replace itself. Install a new version by hand.',
  no_keys:
    'This test build cannot check who made an update, because no signing key exists yet. Install a new version by hand.',
};

export function UpdatesCard() {
  const state = useUpdates();
  const bridge = updates();
  if (!bridge || !state) return null;
  return (
    <Card title="Updates">
      <p>
        This is version {state.version}.
        {state.lastLook &&
          ` The app last asked for a newer one on ${formatDateTime(state.lastLook)}.`}
      </p>
      {state.blocked && <Notice tone="info">{BLOCKED[state.blocked]}</Notice>}
      {(state.blocked === null || state.blocked === 'administrator') && (
        <div className="nx-stack">
          <NextVersion state={state} bridge={bridge} />
          <UpdateSettingsForm
            key={JSON.stringify(state.settings)}
            settings={state.settings}
            bridge={bridge}
          />
        </div>
      )}
    </Card>
  );
}

function NextVersion({ state, bridge }: { state: UpdateState; bridge: Updates }) {
  const action = useAction();
  const [goingBack, setGoingBack] = useState(false);
  const { found, step, settings, problem, blocked, previous } = state;
  const resting = step === 'idle' || step === 'ready';
  const chooseFile = async () => {
    const [file] =
      (await window.nx?.files?.choose({
        kind: 'file',
        title: 'Choose the installer of the new version',
      })) ?? [];
    if (file) await bridge.fromFile(file.id);
  };
  return (
    <>
      <div role="status">
        {step === 'looking' && <Progress label="Asking for a new version" />}
        {step === 'loading' && (
          <Progress
            label={`Loading and checking version ${found?.version ?? ''}`}
            {...(state.progress
              ? {
                  value: state.progress.done / state.progress.total,
                  detail: `${formatBytes(state.progress.done)} of ${formatBytes(state.progress.total)}`,
                }
              : {})}
          />
        )}
        {step === 'installing' && <Progress label="Closing the app" />}
        {resting && found && <Notice tone="info">{sentence(found, state)}</Notice>}
        {resting && !found && !problem && state.lastLook && <p>There is no newer version.</p>}
      </div>
      {resting && problem && <ErrorState problem={problem} compact />}
      {resting && problem && (
        <AllowAddress
          code={problem.code}
          address={settings.address}
          onAllowed={() => bridge.look()}
        />
      )}
      {action.problem && <ErrorState problem={action.problem} compact />}
      {resting && (
        <div className="nx-row">
          {step === 'ready' && found && (
            <Button variant="primary" onClick={() => void bridge.install()}>
              Restart and install version {found.version}
            </Button>
          )}
          {step === 'idle' && found?.file && blocked === null && settings.mode !== 'off' && (
            <Button variant="primary" onClick={() => void bridge.load()}>
              Load version {found.version} ({formatBytes(found.file.size)})
            </Button>
          )}
          {settings.mode !== 'off' && settings.address !== '' && (
            <Button onClick={() => void bridge.look()}>Look for a new version</Button>
          )}
          {blocked === null && (
            <Button
              busy={action.busy === 'file'}
              onClick={() => void action.run('file', chooseFile)}
            >
              Update from a file
            </Button>
          )}
          {blocked === null && previous && (
            <Button onClick={() => setGoingBack(true)}>
              Go back to version {previous.version}
            </Button>
          )}
        </div>
      )}
      {previous && (
        <GoBack
          open={goingBack}
          current={state.version}
          previous={previous}
          onClose={() => setGoingBack(false)}
          onConfirm={() => bridge.goBack()}
        />
      )}
    </>
  );
}

function sentence(found: FoundUpdate, { step, agreed, settings, blocked }: UpdateState): string {
  const { version, held } = found;
  const from = `Version ${version} of ${formatDateTime(found.builtAt)}`;
  if (blocked) {
    const file = found.file ? ` The file is “${found.file.name}” at ${settings.address}.` : '';
    return `${from} is available. Ask an administrator to install it.${file}`;
  }
  if (held === 'did_not_work') {
    return `${from} did not work on this computer, so the app does not install it by itself. A repaired version will have a higher number.`;
  }
  if (step === 'ready') {
    return agreed || (settings.mode === 'automatic' && held === null)
      ? `Version ${version} is ready and was checked. The app installs it when you quit, or right away with the button.`
      : `Version ${version} is ready and was checked. It waits for you.`;
  }
  if (held === 'delay') {
    return `${from} is available. The app waits until it is ${settings.delayDays} days old, as you set below.`;
  }
  if (held === 'stay_on') {
    return `${from} is available. The app stays at version ${settings.stayOn} at most, as you set below.`;
  }
  return `${from} is available.`;
}
