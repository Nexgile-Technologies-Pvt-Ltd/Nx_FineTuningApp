/** Over the open screen, which stays as it is, so that nothing typed there is lost. */
import { Dialog } from '@nexgile/ui';
import { SignInSteps } from './SignInSteps';
import { servers, useServers } from './servers';

export function SignInDialog() {
  const state = useServers();
  const signIn = state?.signIn;
  const server = state?.servers.find((one) => one.id === signIn?.server);
  if (!signIn || !server) return null;
  return (
    <Dialog
      open
      title={`Sign in to “${server.name}”`}
      onClose={() => void servers()?.cancelSignIn()}
    >
      <SignInSteps signIn={signIn} server={server} />
    </Dialog>
  );
}
