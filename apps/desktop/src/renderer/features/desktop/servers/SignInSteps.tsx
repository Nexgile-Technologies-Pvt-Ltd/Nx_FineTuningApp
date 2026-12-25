/** Signing in to a team server: in the browser, with a code or a key. In a dialog, or in place of all screens. */
import {
  Button,
  CheckboxField,
  CodeView,
  ErrorState,
  Form,
  LoadingState,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import type { ServerSignIn, TeamServer } from '../../../../preload/contract';
import { servers, resultOf } from './servers';

const NO_STORE = 'security.secret_store_unavailable';

type Extra = 'emergency' | 'setup';

export function SignInSteps({ signIn, server }: { signIn: ServerSignIn; server: TeamServer }) {
  const [extra, setExtra] = useState<Extra | null>(null);
  const back = () => setExtra(null);
  if (extra === 'emergency') return <EmergencyForm server={server} onBack={back} />;
  if (extra === 'setup') return <KeyForm server={server} isSetup onBack={back} />;
  return (
    <div className="nx-stack">
      <Step signIn={signIn} server={server} />
      {signIn.step !== 'ended' && signIn.step !== 'asking' && signIn.step !== 'key' && (
        <div className="nx-row">
          {signIn.needsSetup ? (
            <Button variant="quiet" onClick={() => setExtra('setup')}>
              Set up the login of this server
            </Button>
          ) : (
            <Button variant="quiet" onClick={() => setExtra('emergency')}>
              The login does not work
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

function Step({ signIn, server }: { signIn: ServerSignIn; server: TeamServer }) {
  const begin = (how?: Parameters<NonNullable<ReturnType<typeof servers>>['signIn']>[1]) =>
    void servers()?.signIn(server.id, how);
  switch (signIn.step) {
    case 'ended':
      return (
        <>
          <p>
            Your session on this server is over. Sign in again to go on. What you typed on this
            screen is still there.
          </p>
          {signIn.problem && <p className="nx-hint">{signIn.problem.detail}</p>}
          <Actions>
            <Button variant="primary" data-autofocus onClick={() => begin()}>
              Sign in
            </Button>
          </Actions>
        </>
      );
    case 'asking':
      return <LoadingState label={`Asking “${server.name}”`} />;
    case 'choose':
      return signIn.logins.length === 0 ? (
        <p>This server has no login service yet. An admin has to set it up first.</p>
      ) : (
        <>
          <p>How do you sign in?</p>
          <Actions>
            {signIn.logins.map((login) => (
              <Button key={login.id} onClick={() => begin({ login: login.id })}>
                {login.name}
              </Button>
            ))}
          </Actions>
        </>
      );
    case 'browser':
      return (
        <>
          <p>
            The login page of your company is open in your browser. Sign in there. The app goes on
            by itself.
          </p>
          <Actions>
            <Button onClick={() => begin()}>Open the page again</Button>
            <Button onClick={() => begin({ byCode: true })}>The browser does not come back</Button>
          </Actions>
        </>
      );
    case 'code':
      return <CodeForm url={signIn.url} />;
    case 'key':
      return <KeyForm server={server} />;
    case 'failed':
      return (
        <>
          {signIn.problem && <ErrorState problem={signIn.problem} compact />}
          <Actions>
            <Button variant="primary" data-autofocus onClick={() => begin()}>
              Try again
            </Button>
            {signIn.problem?.code === NO_STORE && (
              <Button onClick={() => begin({ sessionOnly: true })}>
                Sign in until the app closes
              </Button>
            )}
          </Actions>
        </>
      );
  }
}

function Actions({ children }: { children: React.ReactNode }) {
  return (
    <div className="nx-row">
      {children}
      <Button onClick={() => void servers()?.cancelSignIn()}>Not now</Button>
    </div>
  );
}

function CodeForm({ url }: { url: string | null }) {
  const form = useForm({
    initial: { code: '' },
    validate: ({ code }) => ({ code: code.trim() ? null : 'Enter the code.' }),
    onSubmit: async ({ code }) => void (await resultOf(servers()?.giveCode(code.trim()))),
  });
  return (
    <>
      <p>Sign in on the page in your browser. It shows a code at the end. Enter it here.</p>
      <Form
        form={form}
        submitLabel="Sign in"
        cancelLabel="Not now"
        onCancel={() => void servers()?.cancelSignIn()}
      >
        <TextField
          label="Code from the browser"
          dir="ltr"
          autoComplete="off"
          spellCheck={false}
          {...form.field('code')}
        />
      </Form>
      {url && (
        <CodeView
          label="No page in the browser? Open this address, also on another computer"
          text={url}
        />
      )}
    </>
  );
}

function KeyForm(props: { server: TeamServer; isSetup?: boolean; onBack?: () => void }) {
  const { server, isSetup = false, onBack } = props;
  const form = useForm({
    initial: { key: '', sessionOnly: false },
    validate: ({ key }) => ({
      key: key.trim() ? null : `Enter the ${isSetup ? 'code' : 'key'}.`,
    }),
    onSubmit: async ({ key, sessionOnly }) =>
      void (await resultOf(servers()?.giveKey(server.id, key.trim(), sessionOnly))),
  });
  return (
    <Form
      form={form}
      submitLabel={isSetup ? 'Continue' : 'Sign in'}
      cancelLabel={onBack ? 'Back' : 'Not now'}
      onCancel={onBack ?? (() => void servers()?.cancelSignIn())}
    >
      <TextField
        label={isSetup ? 'Code for the first setup' : 'Key of the server'}
        hint={
          isSetup
            ? 'The person who installed the server has it.'
            : 'Everybody uses the same key on this server. The person who runs it has the key.'
        }
        type="password"
        autoComplete="off"
        {...form.field('key')}
      />
      {form.problem?.code === NO_STORE && (
        <CheckboxField label="Keep it only until the app closes" {...form.check('sessionOnly')} />
      )}
    </Form>
  );
}

function EmergencyForm({ server, onBack }: { server: TeamServer; onBack: () => void }) {
  const form = useForm({
    initial: { code: '', name: '', why: '' },
    validate: ({ code, name, why }) => ({
      code: code.trim() ? null : 'Enter the code.',
      name: name.trim().length >= 2 ? null : 'Enter your name.',
      why: why.trim().length >= 10 ? null : 'Say in a few words what has happened.',
    }),
    onSubmit: async (entry) => void (await resultOf(servers()?.enterInEmergency(server.id, entry))),
  });
  return (
    <Form form={form} submitLabel="Open for an hour" cancelLabel="Back" onCancel={onBack}>
      <p>
        If the login service of your company is down, an emergency code opens the server for an
        hour. The other admins get an alert, and the log marks everything that you do.
      </p>
      <TextField
        label="Emergency code"
        type="password"
        autoComplete="off"
        {...form.field('code')}
      />
      <TextField label="Your name" autoComplete="name" {...form.field('name')} />
      <TextField
        label="Why do you need it?"
        maxLength={250}
        autoComplete="off"
        {...form.field('why')}
      />
    </Form>
  );
}
