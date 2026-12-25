/** What stands in place of all screens while the team server cannot be used. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  ErrorState,
  Load,
  LoadingState,
  Notice,
  type Problem,
  useRequest,
} from '@nexgile/ui';
import { type ComponentType, lazy, type ReactNode, Suspense, useEffect } from 'react';
import { MemoryRouter } from 'react-router';
import type { ServersState, TeamServer } from '../../../../preload/contract';
import { engine } from '../../../app/engine';
import { UpdatesCard } from '../updates/UpdatesCard';
import { SignInSteps } from './SignInSteps';
import { currentOf, servers, useServers } from './servers';

interface Props {
  onSolved: () => void;
}

/** Nobody is signed in there. The browser opens only when the user says so, not at each start of the app. */
export const SignedOut = ({ onSolved }: Props) => (
  <OnServer>
    {(server, state) => <SignInPage server={server} state={state} onSolved={onSolved} />}
  </OnServer>
);

function SignInPage(props: Props & { server: TeamServer; state: ServersState }) {
  const { server, state, onSolved } = props;
  const { isSignedIn } = server;
  useEffect(() => {
    if (isSignedIn) onSolved();
  }, [isSignedIn, onSolved]);
  const { signIn } = state;
  return (
    <Page title={`Sign in to “${server.name}”`} server={server}>
      {signIn?.server === server.id && signIn.step !== 'ended' ? (
        <SignInSteps signIn={signIn} server={server} />
      ) : (
        <div>
          <Button variant="primary" onClick={() => void servers()?.signIn(server.id)}>
            Sign in
          </Button>
        </div>
      )}
    </Page>
  );
}

/** The server does not answer, its certificate is wrong, or something else is. */
export const ServerAway = ({ onSolved }: Props) => (
  <OnServer>
    {(server) => (
      <Page title={`“${server.name}” cannot be used now`} server={server}>
        <Reason onRetry={onSolved} />
      </Page>
    )}
  </OnServer>
);

export const AppTooOld = ({ onSolved }: Props) => (
  <OnServer>
    {(server) => (
      <Page title={`“${server.name}” needs a newer version of this app`} server={server}>
        <Reason onRetry={onSolved} />
        <UpdatesCard />
      </Page>
    )}
  </OnServer>
);

const SETTINGS = '/security/sign-in';

/**
 * The part of `security` for the login. No screen may import from another module, so the list of all
 * features leads there. It is loaded late, because that list imports this file too.
 */
const SignInSettings = lazy(async () => {
  const { allFeatures } = await import('../../../app/features');
  // Asked for on #20: the settings without the frame around them.
  const part = allFeatures.map((it) => it.problemScreens?.['security.sign_in_setup']).find(Boolean);
  if (part) return { default: part as ComponentType };
  const route = allFeatures.flatMap((it) => it.routes).find((it) => it.path === SETTINGS);
  if (!route) throw new Error('The settings of the login are missing.');
  const { screen: Screen } = route;
  return {
    default: () => (
      <MemoryRouter initialEntries={[SETTINGS]}>
        <Screen params={{}} query={new URLSearchParams()} projectId={null} />
      </MemoryRouter>
    ),
  };
});

/** Somebody entered the code for the first setup. It opens nothing else than these settings. */
export const ServerSetup = () => (
  <OnServer>
    {(server) => (
      <Page title={`Set up the login of “${server.name}”`} server={server}>
        <Suspense fallback={<LoadingState label="Loading the settings of the login" />}>
          <SignInSettings />
        </Suspense>
        <Notice
          tone="info"
          title="When everything is set up"
          action={
            <Button variant="primary" onClick={() => void servers()?.signOut(server.id)}>
              Leave the setup
            </Button>
          }
        >
          Leave the setup, then sign in with your own login. The code for the first setup stops
          working when the first admin has signed in.
        </Notice>
      </Page>
    )}
  </OnServer>
);

/** The app has put the reason into the status, which is all that this screen can ask for. */
function Reason({ onRetry }: { onRetry: () => void }) {
  const status = useRequest((signal) => unwrap(engine.GET('/api/v1/core/status', { signal })), []);
  return (
    <Load state={status} loadingLabel="Asking the server">
      {({ workspace_problem: problem }) =>
        problem ? (
          <ErrorState
            problem={problem satisfies Problem}
            onRetry={() => {
              status.reload();
              onRetry();
            }}
          />
        ) : null
      }
    </Load>
  );
}

function OnServer(props: { children: (server: TeamServer, state: ServersState) => ReactNode }) {
  const state = useServers();
  const server = currentOf(state);
  if (state && server) return props.children(server, state);
  return (
    <main className="app-start">
      <LoadingState label="Looking for your team servers" />
    </main>
  );
}

function Page(props: { title: string; server: TeamServer; children: ReactNode }) {
  return (
    <main className="app-start">
      <div className="nx-stack">
        <h1 tabIndex={-1}>{props.title}</h1>
        <p dir="ltr" className="nx-hint">
          {props.server.address}
        </p>
        {props.children}
        <div>
          <Button icon="computer" onClick={() => void servers()?.use(null)}>
            Work on this computer
          </Button>
        </div>
      </div>
    </main>
  );
}
