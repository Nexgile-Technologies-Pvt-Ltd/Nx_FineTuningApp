import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ErrorState,
  Load,
  Notice,
  type Problem,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useEffect, useState } from 'react';
import { engine } from '../../app/engine';

type SignIn = Schemas['SignInInfo'];

const LOOK_EVERY_MS = 1500;

/** For a source where a person signs in. Shows `children` once somebody is signed in. */
export function AccountSignIn(props: {
  sourceId: string;
  /** Whose account it is. */
  account: string;
  children?: ReactNode;
}) {
  const path = { params: { path: { source_id: props.sourceId } } };
  const [started, setStarted] = useState<SignIn | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const state = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/sources/connections/{source_id}/sign-in', { ...path, signal })),
    [props.sourceId],
  );

  useEffect(() => {
    if (started?.state !== 'waiting') return undefined;
    const timer = setInterval(() => {
      unwrap(
        engine.GET('/api/v1/sources/connections/{source_id}/sign-in', {
          params: { path: { source_id: props.sourceId } },
        }),
      ).then(
        (now) => {
          if (now.state !== 'waiting') setStarted(now);
        },
        // The next look can work. The engine may only be starting again.
        () => undefined,
      );
    }, LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [started, props.sourceId]);

  async function start() {
    setProblem(null);
    setBusy(true);
    try {
      const now = await unwrap(
        engine.POST('/api/v1/sources/connections/{source_id}/sign-in', {
          ...path,
          body: { session_only: false },
        }),
      );
      setStarted(now);
      if (now.address) openInBrowser(now.address);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Load state={state} loadingLabel="Looking whether you are signed in">
      {(saved) => {
        const now = started ?? saved;
        const signedIn = now.state === 'signed_in';
        return (
          <>
            <Card
              title={`${props.account} account`}
              actions={
                <Button
                  variant={signedIn ? 'secondary' : 'primary'}
                  busy={busy}
                  onClick={() => void start()}
                >
                  {signedIn
                    ? 'Sign in again'
                    : now.state === 'waiting'
                      ? 'Start again'
                      : `Sign in with ${props.account}`}
                </Button>
              }
            >
              <div aria-live="polite" className="nx-stack">
                <p>{WORDS[now.state](now)}</p>
                {now.state === 'waiting' && now.address && (
                  <div>
                    <Button onClick={() => openInBrowser(now.address ?? '')}>
                      Open the page of {props.account} again
                    </Button>
                  </div>
                )}
                {now.state === 'failed' && (
                  <Notice tone="bad" title={now.error ?? 'The sign-in did not work.'}>
                    {now.next_step}
                  </Notice>
                )}
                {problem && <ErrorState problem={problem} compact />}
              </div>
            </Card>
            {signedIn && props.children}
          </>
        );
      }}
    </Load>
  );
}

const WORDS: Record<SignIn['state'], (now: SignIn) => string> = {
  not_signed_in: () =>
    'Nobody is signed in for this source. The sign-in opens in your browser, so the app never sees your password.',
  waiting: () => 'Sign in on the page that opened in your browser. The app waits for it.',
  signed_in: (now) => `Signed in as ${now.account ?? 'your account'}.`,
  failed: () => 'You are not signed in.',
};

/** The desktop app shows the address first and asks. In a browser, a new tab opens. */
function openInBrowser(address: string) {
  const app = window.nx?.app;
  if (app) void app.openLink(address);
  else window.open(address, '_blank', 'noopener');
}
