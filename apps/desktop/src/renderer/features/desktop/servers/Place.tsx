/** On every screen: where the user works, and what is wrong with the way to the server. */
import { Button, EndsSoon, formatDateTime, Icon, Notice } from '@nexgile/ui';
import { currentOf, servers, useServers } from './servers';

/** In the top bar. It leads to the list of all places. */
export function Place({ workspace }: { workspace: string | null }) {
  const server = currentOf(useServers());
  const name = server?.name ?? workspace;
  if (name === null) return null;
  return (
    <a href="#/desktop/workspaces" className="desktop-place">
      <Icon name={server ? 'cloud' : 'computer'} />
      <span className="desktop-place-kind">{server ? 'Team server:' : 'This computer:'}</span>
      <span dir="auto">{name}</span>
    </a>
  );
}

const WARN_MINUTES = 10;

/** Above every screen, only while there is something to say. */
export function ServerNews() {
  const state = useServers();
  const server = currentOf(state);
  if (!state || !server) return null;
  const signIn = () => void servers()?.signIn(server.id);
  if (!server.isSignedIn && !state.signIn) {
    return (
      <Notice
        tone="bad"
        title={`You are not signed in to “${server.name}”`}
        action={<Button onClick={signIn}>Sign in</Button>}
      >
        Nothing can be loaded or saved until you are. This screen stays as it is.
      </Notice>
    );
  }
  return (
    <>
      {state.copyOf && (
        <Notice tone="warn" title={`“${server.name}” does not answer`}>
          You see what the app has loaded since {formatDateTime(state.copyOf)}. Nothing can be
          changed until the server is back. The app looks for it by itself.
        </Notice>
      )}
      <EndsSoon
        what={`Your session on “${server.name}”`}
        at={server.isSignedIn ? server.endsAt : null}
        warnMinutes={WARN_MINUTES}
        action={<Button onClick={signIn}>Sign in again</Button>}
      >
        Sign in again to go on. What you typed on this screen stays.
      </EndsSoon>
    </>
  );
}
