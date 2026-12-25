/**
 * The team servers: which one the screens work on, and signing in there.
 *
 * The engine keeps the list, the keys and the copies of pages. This part only tells it what the user wants,
 * opens the browser, and holds back what the screens ask for while nobody is signed in.
 * The choices are in docs/decisions/E03.10.md.
 */
import type {
  Answered,
  ApiRequest,
  ApiResponse,
  Problem,
  ServerFound,
  ServerSignIn,
  ServersState,
  TeamServer,
} from '../../preload/contract';
import type { EngineClient } from '../engine/client';
import { BrowserAnswer } from './browser-answer';

const SERVERS = '/api/v1/desktop/team-servers';
/** The session of a person who is only typing has to stay open. A server may end it after 5 idle minutes. */
const TELL_EVERY = 4 * 60_000;

export interface ServersParts {
  client: EngineClient;
  /** Survives a restart of the app. */
  chosen: { get(): string | null; set(id: string | null): void };
  openExternal(url: string): Promise<void>;
  changed(state: ServersState): void;
  /** Loads the window again with this screen, because another place has other data. */
  startAgain(route: string): void;
  /** The user is in the browser, and what they wait for is in the app. */
  toFront(): void;
  now?: () => number;
}

interface Listed {
  id: string;
  name: string;
  address: string;
  version: string;
  sign_in: 'people' | 'key';
  is_signed_in: boolean;
  person: string | null;
  person_id: string | null;
  ends_at: string | null;
  is_managed: boolean;
}

interface Logins {
  address: string;
  version: string;
  sign_in: 'people' | 'key';
  logins: { id: string; name: string }[];
  needs_setup: boolean;
}

export interface SignInChoice {
  login?: string | undefined;
  byCode?: boolean | undefined;
  sessionOnly?: boolean | undefined;
}

type Waiting = (goOn: boolean) => void;

export class TeamServers {
  private servers: readonly Listed[] = [];
  private signInNow: ServerSignIn | null = null;
  /** Changes with each step of the user, so that a late answer to an older one does nothing. */
  private turn = 0;
  private browser: BrowserAnswer | null = null;
  private waiting = new Set<Waiting>();
  /** The user does not want to sign in now, so the app does not ask again by itself. */
  private declined = false;
  private copyOf: string | null = null;
  /** The window still has the screens of the place before. They must not send anything to the new one. */
  isLeaving = false;
  /** By the ID of the server: who was signed in last. The engine forgets them when a session ends. */
  private readonly people = new Map<string, string | null>();
  private heard = 0;

  constructor(private readonly parts: ServersParts) {}

  /** The ID of the server on which the screens work, or null for this computer. */
  get current(): string | null {
    return this.currentServer?.id ?? null;
  }

  /** For the title of the window. */
  get currentName(): string | null {
    return this.currentServer?.name ?? null;
  }

  nameOf(id: string | null): string {
    const server = this.servers.find((one) => one.id === id);
    return server ? `the team server “${server.name}”` : 'this computer';
  }

  /** Undefined when nobody has added this server here. */
  idAt(address: string): string | undefined {
    return this.servers.find((one) => new URL(one.address).origin === address)?.id;
  }

  private get currentServer(): Listed | undefined {
    const chosen = this.parts.chosen.get();
    return this.servers.find((one) => one.id === chosen);
  }

  /** Asks the engine again. Call it before a window starts: another workspace has other servers. */
  async refresh(): Promise<ServersState> {
    const answer = await this.ask<{ items: Listed[] }>('GET', '');
    if (answer.value) {
      this.servers = answer.value.items;
      for (const one of this.servers) {
        if (one.is_signed_in) this.people.set(one.id, one.person_id);
      }
    } else if (answer.problem.code !== 'engine_not_ready') {
      this.servers = []; // no workspace is open
    }
    this.tell();
    return this.state();
  }

  state(): ServersState {
    return {
      current: this.current,
      servers: this.servers.map(viewOf),
      signIn: this.signInNow,
      copyOf: this.copyOf,
    };
  }

  // -- the list ------------------------------------------------------------------------------------------ //

  async look(address: string, internal: boolean): Promise<Answered<ServerFound>> {
    const answer = await this.ask<Logins>('POST', '/look', { address, internal });
    if (!answer.value) return answer;
    const { version, sign_in: signIn, needs_setup: needsSetup } = answer.value;
    return { value: { address: answer.value.address, version, signIn, needsSetup }, problem: null };
  }

  async add(server: {
    address: string;
    name: string;
    internal: boolean;
  }): Promise<Answered<TeamServer>> {
    const answer = await this.ask<Listed>('POST', '', server);
    await this.refresh();
    return answer.value ? { value: viewOf(answer.value), problem: null } : answer;
  }

  async remove(id: string): Promise<Answered<null>> {
    if (this.signInNow?.server === id) this.cancelSignIn();
    const wasCurrent = this.current === id;
    const { problem } = await this.ask<null>('DELETE', `/${id}`);
    await this.refresh();
    if (!problem && wasCurrent) this.use(null);
    return problem ? { value: null, problem } : { value: null, problem: null };
  }

  /** Works there from now on. Whoever calls it has asked about unsaved changes. */
  use(id: string | null, route = '/'): void {
    this.cancelSignIn();
    this.declined = false;
    this.copyOf = null;
    this.parts.chosen.set(this.servers.some((one) => one.id === id) ? id : null);
    this.isLeaving = true;
    this.parts.startAgain(route);
  }

  // -- signing in ------------------------------------------------------------------------------------------ //

  async signIn(id: string, how: SignInChoice = {}): Promise<void> {
    const turn = this.begin(id);
    const asked = await this.ask<Logins>('GET', `/${id}/logins`);
    if (turn !== this.turn) return;
    if (!asked.value) return this.failed(asked.problem);
    const { logins, needs_setup: needsSetup, sign_in: kind } = asked.value;
    const known = { logins, needsSetup };
    if (kind === 'key') return this.step({ ...known, step: 'key' });
    const login = how.login ?? (logins.length === 1 ? logins[0]?.id : undefined);
    if (login === undefined) return this.step({ ...known, step: 'choose' });

    this.step(known);
    const browser = how.byCode ? null : await BrowserAnswer.open().catch(() => null);
    if (turn !== this.turn) return browser?.close();
    this.browser = browser;
    const begun = await this.ask<{ url: string; state: string }>('POST', `/${id}/sign-in`, {
      login_id: login,
      port: browser?.port ?? null,
      session_only: how.sessionOnly ?? false,
    });
    if (turn !== this.turn) return;
    if (!begun.value) return this.failed(begun.problem);
    const { url, state } = begun.value;
    const address = this.servers.find((one) => one.id === id)?.address;
    if (new URL(url).origin !== address) return this.failed(WRONG_PAGE);
    browser?.waitFor(state, async (code) => {
      this.parts.toFront();
      return this.finish(turn, code, state);
    });
    this.step({ step: browser ? 'browser' : 'code', url });
    try {
      await this.parts.openExternal(url);
    } catch {
      // The user opens the address by hand, maybe on another computer, and copies the code.
      if (turn === this.turn && browser) await this.signIn(id, { ...how, login, byCode: true });
    }
  }

  async giveCode(code: string): Promise<Answered<null>> {
    const server = this.signInNow?.step === 'code' ? this.signInNow.server : null;
    if (server === null) return { value: null, problem: TOO_LATE };
    return this.enter(`/${server}/sign-in/finish`, { code });
  }

  giveKey(id: string, key: string, sessionOnly: boolean): Promise<Answered<null>> {
    return this.enter(`/${id}/key`, { key, session_only: sessionOnly });
  }

  enterInEmergency(
    id: string,
    entry: { code: string; name: string; why: string },
  ): Promise<Answered<null>> {
    return this.enter(`/${id}/emergency`, entry);
  }

  /** What waited for it fails now, and the screens say that nobody is signed in. */
  cancelSignIn(): void {
    if (this.signInNow === null) return;
    this.stop();
    this.declined = true;
    this.signInNow = null;
    this.letGo(false);
    this.tell();
  }

  async signOut(id: string): Promise<Answered<{ endedThere: boolean }>> {
    if (this.signInNow?.server === id) this.cancelSignIn();
    if (this.current === id) this.declined = true;
    const answer = await this.ask<{ ended_there: boolean }>('POST', `/${id}/sign-out`);
    this.people.delete(id);
    await this.refresh();
    if (!answer.value) return answer;
    if (this.current === id) this.use(null);
    return { value: { endedThere: answer.value.ended_there }, problem: null };
  }

  private begin(id: string): number {
    this.stop();
    this.declined = false;
    this.signInNow = { ...NOTHING, server: id, step: 'asking' };
    this.tell();
    return this.turn;
  }

  private stop(): void {
    this.turn += 1;
    this.browser?.close();
    this.browser = null;
  }

  private step(change: Partial<ServerSignIn>): void {
    if (!this.signInNow) return;
    this.signInNow = { ...this.signInNow, problem: null, ...change };
    this.tell();
  }

  private failed(problem: Problem): void {
    this.stop();
    this.step({ step: 'failed', problem });
  }

  /** For what the user types in. A slip of the pen is corrected on the same form. */
  private async enter(path: string, body: unknown): Promise<Answered<null>> {
    const { turn } = this;
    const done = await this.ask<Listed>('POST', path, body);
    if (!done.value) return done;
    if (turn === this.turn) await this.signedIn(done.value);
    else await this.refresh();
    return { value: null, problem: null };
  }

  /** For the code that the browser has brought. Returns whether the user is signed in now. */
  private async finish(turn: number, code: string, state: string): Promise<boolean> {
    const now = this.signInNow;
    if (turn !== this.turn || !now) return false;
    this.step({ step: 'asking' });
    const done = await this.ask<Listed>('POST', `/${now.server}/sign-in/finish`, { code, state });
    if (turn !== this.turn) return false;
    if (done.value) await this.signedIn(done.value);
    else this.failed(done.problem);
    return done.value !== null;
  }

  private async signedIn(server: Listed): Promise<void> {
    const before = this.people.get(server.id);
    const isAnother = before !== undefined && before !== server.person_id;
    this.stop();
    this.signInNow = null;
    this.heard = this.now();
    this.people.set(server.id, server.person_id);
    await this.refresh();
    if (server.id !== this.current) {
      this.use(server.id);
    } else if (isAnother) {
      // What the last person typed must not be sent in the name of this one.
      this.letGo(false);
      this.parts.startAgain('/');
    } else {
      this.letGo(true);
    }
  }

  // -- for the requests of the screens ------------------------------------------------------------------------ //

  /**
   * The session on the server is over. Resolves to true when the same person has signed in again, so that the
   * request can be sent once more and nothing that they typed is lost.
   */
  signedInAgain(id: string, problem: Problem, signal?: AbortSignal): Promise<boolean> {
    const isKnown = this.servers.some((one) => one.id === id);
    if (this.declined || !isKnown || this.current !== id || signal?.aborted) {
      return Promise.resolve(false);
    }
    return new Promise((resolve) => {
      const wait: Waiting = (goOn) => {
        this.waiting.delete(wait);
        resolve(goOn && !signal?.aborted);
      };
      this.waiting.add(wait);
      signal?.addEventListener('abort', () => wait(false), { once: true });
      if (this.signInNow?.server === id) return;
      this.signInNow = { ...NOTHING, server: id, step: 'ended', problem };
      this.tell();
      void this.refresh();
    });
  }

  /** The window begins from nothing, so nobody waits for these answers any more. */
  windowStarts(): void {
    this.isLeaving = false;
    this.letGo(false);
    if (this.signInNow?.step === 'ended') this.signInNow = null;
  }

  /** Null when the server itself has answered, or since when the screens show a copy. The oldest one counts. */
  noteCopy(copyOf: string | null): void {
    if (copyOf !== null && this.copyOf !== null && this.copyOf <= copyOf) return;
    if (this.copyOf === copyOf) return;
    this.copyOf = copyOf;
    this.tell();
  }

  /** The server was updated. Returns why this app does not fit it any more. */
  async problemWithVersion(version: string): Promise<Problem | null> {
    const server = this.currentServer;
    if (!server || server.version === version) return null;
    const { problem } = await this.ask<Logins>('GET', `/${server.id}/logins`);
    return problem?.code === 'desktop.app_too_old' ? problem : null;
  }

  /** Call it when a request goes out because of the user. */
  noteUse(): void {
    this.heard = this.now();
  }

  /** The user types or moves the mouse. The server learns of it, or it would end a session that is in use. */
  noteInput(): void {
    const server = this.servers.find((one) => one.id === this.current);
    if (!server?.is_signed_in || server.sign_in === 'key') return;
    if (this.now() - this.heard < TELL_EVERY) return;
    this.noteUse();
    void this.parts.client.request({ path: onServer(server.id, '/api/v1/security/session') });
  }

  private letGo(goOn: boolean): void {
    for (const wait of [...this.waiting]) wait(goOn);
  }

  private tell(): void {
    if (!this.isLeaving) this.parts.changed(this.state());
  }

  private now(): number {
    return (this.parts.now ?? Date.now)();
  }

  private async ask<T>(
    method: 'GET' | 'POST' | 'DELETE',
    path: string,
    json?: unknown,
  ): Promise<Answered<T>> {
    const request: ApiRequest = { method, path: SERVERS + path };
    if (json !== undefined) request.json = json;
    const answer = await this.parts.client.request(request);
    const text = new TextDecoder().decode(answer.body);
    if (answer.ok) return { value: (text === '' ? null : JSON.parse(text)) as T, problem: null };
    return { value: null, problem: problemIn(answer) };
  }
}

const TOO_LATE: Problem = {
  status: 409,
  code: 'desktop.sign_in_over',
  detail: 'This sign-in is over.',
  next_step: 'Start to sign in again.',
};

const WRONG_PAGE: Problem = {
  status: 502,
  code: 'desktop.wrong_sign_in_page',
  detail: 'The page for the sign-in does not belong to this server, so the app does not open it.',
  next_step: 'Tell the person who runs the server.',
};

const NOTHING: Omit<ServerSignIn, 'server'> = {
  step: 'asking',
  logins: [],
  needsSetup: false,
  url: null,
  problem: null,
};

/** The same request, on its way through the engine to a server. */
export const onServer = (id: string, path: string): string => `${SERVERS}/${id}${path}`;

export function problemIn(answer: ApiResponse): Problem {
  try {
    const found = JSON.parse(new TextDecoder().decode(answer.body)) as Partial<Problem>;
    if (typeof found.code === 'string' && typeof found.detail === 'string') {
      return { status: answer.status, next_step: 'Try again.', ...found } as Problem;
    }
  } catch {
    // Not the format of the app.
  }
  return {
    status: answer.status,
    code: 'desktop.unclear_answer',
    detail: 'The answer cannot be read.',
    next_step: 'Try again.',
  };
}

const viewOf = (one: Listed): TeamServer => ({
  id: one.id,
  name: one.name,
  address: one.address,
  version: one.version,
  signIn: one.sign_in,
  isSignedIn: one.is_signed_in,
  person: one.person,
  endsAt: one.ends_at,
  isManaged: one.is_managed,
});
