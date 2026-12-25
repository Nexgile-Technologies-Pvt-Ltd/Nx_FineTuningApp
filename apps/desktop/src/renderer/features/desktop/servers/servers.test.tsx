import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  NxBridge,
  Problem,
  ServerSignIn,
  ServersState,
  TeamServer,
} from '../../../../preload/contract';
import type { Bridge } from '../../../../shared/bridge';
import { Place, ServerNews } from './Place';
import { AppTooOld, ServerAway, SignedOut } from './ServerProblem';
import { ServersCard } from './ServersCard';
import { SignInDialog } from './SignInDialog';

// jsdom has no dialogs.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const team: TeamServer = {
  id: '0193f000-0000-7000-8000-000000000001',
  name: 'Sample team',
  address: 'https://nx.example.com',
  version: '0.1.0',
  signIn: 'people',
  isSignedIn: true,
  person: 'Ana Diaz',
  endsAt: null,
  isManaged: false,
};
const other: TeamServer = {
  ...team,
  id: '0193f000-0000-7000-8000-000000000002',
  name: 'Other team',
  isSignedIn: false,
  person: null,
};
const problem = (code: string, detail: string): Problem => ({
  status: 409,
  code,
  detail,
  next_step: 'Wait a moment.',
});
const done = { value: null, problem: null };

let state: ServersState;
let changed: (next: ServersState) => void;
let request: ReturnType<typeof vi.fn<Bridge['request']>>;
let workspaceProblem: Problem | null;
const servers = {
  state: vi.fn(async () => state),
  look: vi.fn<NxBridge['servers']['look']>(),
  add: vi.fn<NxBridge['servers']['add']>(),
  remove: vi.fn<NxBridge['servers']['remove']>(),
  use: vi.fn(async () => {}),
  signIn: vi.fn(async () => {}),
  giveCode: vi.fn<NxBridge['servers']['giveCode']>(),
  giveKey: vi.fn<NxBridge['servers']['giveKey']>(),
  enterInEmergency: vi.fn<NxBridge['servers']['enterInEmergency']>(),
  cancelSignIn: vi.fn(async () => {}),
  signOut: vi.fn<NxBridge['servers']['signOut']>(),
  onState: (tell: (next: ServersState) => void) => {
    changed = tell;
    return () => {};
  },
};

beforeEach(() => {
  state = { current: team.id, servers: [team, other], signIn: null, copyOf: null };
  workspaceProblem = null;
  request = vi.fn<Bridge['request']>(async () => ({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ workspace: null, workspace_problem: workspaceProblem }),
  }));
  window.nx = { request, servers } as unknown as NonNullable<typeof window.nx>;
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  window.nx = undefined;
});

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const fill = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const step = (change: Partial<ServerSignIn>): ServerSignIn => ({
  server: team.id,
  step: 'asking',
  logins: [],
  needsSetup: false,
  url: null,
  problem: null,
  ...change,
});

describe('the label on every screen', () => {
  it('says whether the data is on this computer or on a team server', async () => {
    render(<Place workspace="Mine" />);
    await screen.findByRole('link', { name: /^Team server:\s*Sample team$/ });
    act(() => changed({ ...state, current: null }));
    screen.getByRole('link', { name: /^This computer:\s*Mine$/ });
  });

  it('works in the simple window without team servers', () => {
    window.nx = { request };
    render(<Place workspace="Mine" />);
    screen.getByRole('link', { name: /^This computer:\s*Mine$/ });
    render(<ServersCard />);
    expect(screen.queryByText('Team servers')).toBeNull();
  });
});

describe('what stands above every screen', () => {
  it('is nothing while all is well, or on this computer', async () => {
    const { container } = render(<ServerNews />);
    await act(async () => {});
    expect(container.textContent).toBe('');
    act(() => changed({ ...state, current: null, copyOf: '2026-12-25T09:00:00Z' }));
    expect(container.textContent).toBe('');
  });

  it('tells that the pages are copies, and that nothing can be changed', async () => {
    state.copyOf = '2026-12-25T09:00:00Z';
    render(<ServerNews />);
    await screen.findByText('“Sample team” does not answer');
    screen.getByText(/Nothing can be changed until the server is back/);
  });

  it('offers to sign in again after “Not now”', async () => {
    state.servers = [{ ...team, isSignedIn: false }];
    render(<ServerNews />);
    await screen.findByText('You are not signed in to “Sample team”');
    press('Sign in');
    expect(servers.signIn).toHaveBeenCalledWith(team.id);
  });

  it('warns before the session ends', async () => {
    const endsAt = new Date(Date.now() + 5 * 60_000).toISOString();
    state.servers = [{ ...team, endsAt }];
    render(<ServerNews />);
    fireEvent.click(await screen.findByRole('button', { name: 'Sign in again' }));
    expect(servers.signIn).toHaveBeenCalledWith(team.id);
  });
});

describe('signing in', () => {
  it('says why the session is over, and that nothing typed is lost', async () => {
    const why = problem('desktop.server_signed_out', 'You have no role on this server any more.');
    state.signIn = step({ step: 'ended', problem: why });
    render(<SignInDialog />);
    await screen.findByText(why.detail);
    screen.getByText(/What you typed on this screen is still there/);
    press('Not now');
    expect(servers.cancelSignIn).toHaveBeenCalled();
    press('Sign in');
    expect(servers.signIn).toHaveBeenCalledWith(team.id, undefined);
  });

  it('lets the user choose the login', async () => {
    state.signIn = step({ step: 'choose', logins: [{ id: 'okta', name: 'Sample login' }] });
    render(<SignInDialog />);
    fireEvent.click(await screen.findByRole('button', { name: 'Sample login' }));
    expect(servers.signIn).toHaveBeenCalledWith(team.id, { login: 'okta' });
  });

  it('goes on with a code when the browser cannot come back', async () => {
    state.signIn = step({ step: 'browser' });
    render(<SignInDialog />);
    fireEvent.click(await screen.findByRole('button', { name: 'The browser does not come back' }));
    expect(servers.signIn).toHaveBeenCalledWith(team.id, { byCode: true });
    act(() =>
      changed({ ...state, signIn: step({ step: 'code', url: 'https://nx.example.com/x' }) }),
    );
    press('Sign in');
    screen.getByText('Enter the code.');
    servers.giveCode.mockResolvedValueOnce({ value: null, problem: problem('x', 'Wrong code.') });
    fill('Code from the browser', ' ABCD ');
    press('Sign in');
    await screen.findByText('Wrong code.');
    expect(servers.giveCode).toHaveBeenCalledWith('ABCD');
    screen.getByText('https://nx.example.com/x');
  });

  it('keeps a key only until the app closes when the computer has no safe place for it', async () => {
    state.signIn = step({ step: 'key' });
    render(<SignInDialog />);
    const refused = problem('security.secret_store_unavailable', 'No safe place.');
    servers.giveKey.mockResolvedValueOnce({ value: null, problem: refused });
    fireEvent.change(await screen.findByLabelText('Key of the server'), { target: { value: 'k' } });
    expect((screen.getByLabelText('Key of the server') as HTMLInputElement).type).toBe('password');
    press('Sign in');
    fireEvent.click(await screen.findByLabelText('Keep it only until the app closes'));
    servers.giveKey.mockResolvedValueOnce(done);
    press('Sign in');
    await waitFor(() => expect(servers.giveKey).toHaveBeenLastCalledWith(team.id, 'k', true));
    expect(servers.giveKey.mock.calls[0]).toEqual([team.id, 'k', false]);
  });

  it('offers the same for a login', async () => {
    const refused = problem('security.secret_store_unavailable', 'No safe place.');
    state.signIn = step({ step: 'failed', problem: refused });
    render(<SignInDialog />);
    fireEvent.click(await screen.findByRole('button', { name: 'Sign in until the app closes' }));
    expect(servers.signIn).toHaveBeenCalledWith(team.id, { sessionOnly: true });
  });

  it('takes an emergency code only with a name and a reason', async () => {
    state.signIn = step({ step: 'browser' });
    render(<SignInDialog />);
    fireEvent.click(await screen.findByRole('button', { name: 'The login does not work' }));
    fill('Emergency code', 'made-up');
    press('Open for an hour');
    screen.getByText('Enter your name.');
    expect(servers.enterInEmergency).not.toHaveBeenCalled();
    fill('Your name', 'Ana Diaz');
    fill('Why do you need it?', 'The login service is down.');
    servers.enterInEmergency.mockResolvedValueOnce(done);
    press('Open for an hour');
    await waitFor(() =>
      expect(servers.enterInEmergency).toHaveBeenCalledWith(team.id, {
        code: 'made-up',
        name: 'Ana Diaz',
        why: 'The login service is down.',
      }),
    );
  });

  it('opens the setup of a new server with its code', async () => {
    state.signIn = step({ step: 'choose', needsSetup: true });
    render(<SignInDialog />);
    await screen.findByText(/has no login service yet/);
    press('Set up the login of this server');
    fill('Code for the first setup', 'made-up');
    servers.giveKey.mockResolvedValueOnce(done);
    press('Continue');
    await waitFor(() => expect(servers.giveKey).toHaveBeenCalledWith(team.id, 'made-up', false));
  });
});

describe('the list of the team servers', () => {
  const found = { address: team.address, version: '0.1.0', signIn: 'people', needsSetup: false };

  it('adds a server of the own network only after a yes, and signs in there', async () => {
    state = { ...state, current: null, servers: [] };
    const internal = problem('desktop.server_internal', 'This address is in your own network.');
    servers.look
      .mockResolvedValueOnce({ value: null, problem: internal })
      .mockResolvedValueOnce({ value: { ...found, signIn: 'people' }, problem: null });
    render(<ServersCard />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add a team server' }));
    press('Look for the server');
    screen.getByText('Enter the address of the server.');
    fill('Address of the server', ' nx.example.com ');
    press('Look for the server');
    await screen.findByText(internal.detail);
    press('Connect');
    await screen.findByText('Found a team server');
    expect(servers.look.mock.calls).toEqual([
      ['nx.example.com', false],
      ['nx.example.com', true],
    ]);
    fill('Name', 'Sample team');
    servers.add.mockResolvedValueOnce({ value: team, problem: null });
    press('Add and sign in');
    await waitFor(() => expect(servers.signIn).toHaveBeenCalledWith(team.id));
    const wanted = { address: team.address, name: 'Sample team', internal: true };
    expect(servers.add).toHaveBeenCalledWith(wanted);
  });

  it('says what is wrong with an address, and keeps what was typed', async () => {
    render(<ServersCard />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add a team server' }));
    const wrong = problem('desktop.server_certificate', 'The certificate has expired.');
    servers.look.mockResolvedValueOnce({ value: null, problem: wrong });
    fill('Address of the server', 'nx.example.com');
    press('Look for the server');
    await screen.findByText('The certificate has expired.');
    expect(screen.getByLabelText<HTMLInputElement>('Address of the server').value).toBe(
      'nx.example.com',
    );
  });

  it('signs out after a question', async () => {
    render(<ServersCard />);
    const row = await screen.findByRole('row', { name: /Ana Diaz/ });
    within(row).getByText('Open now');
    expect(within(row).queryByRole('button', { name: 'Open' })).toBeNull();
    fireEvent.click(within(row).getByRole('button', { name: 'More' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Sign out' }));
    screen.getByText(/removes your sign-in from this computer, and the pages/);
    servers.signOut.mockResolvedValueOnce({ value: { endedThere: true }, problem: null });
    press('Sign out');
    await waitFor(() => expect(servers.signOut).toHaveBeenCalledWith(team.id));
  });
});

describe('pages in place of all screens', () => {
  it('waits for the sign-in, then goes on', async () => {
    state.servers = [{ ...team, isSignedIn: false }];
    const onSolved = vi.fn();
    render(<SignedOut onSolved={onSolved} />);
    await screen.findByRole('heading', { name: 'Sign in to “Sample team”' });
    expect(servers.signIn).not.toHaveBeenCalled(); // no browser opens by itself
    press('Sign in');
    expect(servers.signIn).toHaveBeenCalledWith(team.id);
    expect(onSolved).not.toHaveBeenCalled();
    act(() => changed({ ...state, servers: [team] }));
    expect(onSolved).toHaveBeenCalled();
  });

  it('says why the server cannot be used, and leads back to this computer', async () => {
    workspaceProblem = problem('desktop.server_away', 'nx.example.com does not answer.');
    const onSolved = vi.fn();
    render(<ServerAway onSolved={onSolved} />);
    await screen.findByText('nx.example.com does not answer.');
    press('Try again');
    expect(onSolved).toHaveBeenCalled();
    press('Work on this computer');
    expect(servers.use).toHaveBeenCalledWith(null);
  });

  it('shows the updates when the app is too old', async () => {
    workspaceProblem = problem('desktop.app_too_old', 'You have 0.1.0.');
    render(<AppTooOld onSolved={() => {}} />);
    await screen.findByRole('heading', { name: '“Sample team” needs a newer version of this app' });
    await screen.findByText('You have 0.1.0.');
  });
});
