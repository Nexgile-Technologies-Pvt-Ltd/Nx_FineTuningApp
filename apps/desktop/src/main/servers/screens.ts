/**
 * Sends what a screen asks for to the place where the user works: the engine on this computer, or a team
 * server through that engine.
 */
import {
  type ApiRequest,
  type ApiResponse,
  COPY_OF,
  type DownloadRequest,
  ON_THIS_COMPUTER,
  type Problem,
} from '../../preload/contract';
import { type EngineClient, problemResponse } from '../engine/client';
import { onServer, problemIn, type TeamServers } from './servers';

const STATUS = '/api/v1/core/status';
/** A request that nobody waits for. It does not keep a session open that nobody uses. */
export const BACKGROUND = { 'x-nx-background': '1' };

const SIGNED_OUT = 'desktop.server_signed_out';
/**
 * Reasons that have a screen of their own in `features/desktop/feature.tsx`. It stands in place of all others,
 * because without an answer to the first question no screen can work.
 */
const OWN_SCREENS: Record<string, string> = {
  [SIGNED_OUT]: SIGNED_OUT,
  'security.setup_code_not_allowed': 'desktop.server_setup',
  'desktop.app_too_old': 'desktop.app_too_old',
};
const ANY_OTHER = 'desktop.server_away';

const LEAVING = problemResponse({
  status: 499,
  code: 'request_cancelled',
  detail: 'The window goes to another place.',
  next_step: 'Nothing to do.',
});

export class ScreenRequests {
  constructor(
    private readonly client: EngineClient,
    private readonly servers: TeamServers,
    /** Whether the user has just touched the window. */
    private readonly isInUse: () => boolean,
  ) {}

  /** The server for this request, or null for this computer. */
  serverFor(headers?: Record<string, string>): string | null {
    const isHere = Object.keys(headers ?? {}).some(
      (name) => name.toLowerCase() === ON_THIS_COMPUTER,
    );
    return isHere ? null : this.servers.current;
  }

  async request(request: ApiRequest, signal?: AbortSignal): Promise<ApiResponse> {
    if (this.servers.isLeaving) return LEAVING;
    // Each window begins with this question. Another workspace may be open by now, with other servers.
    const isStart =
      request.path === STATUS && ON_THIS_COMPUTER in (request.headers ?? {}) === false;
    if (isStart) await this.servers.refresh();
    const id = this.serverFor(request.headers);
    if (id === null) return this.client.request(request, signal);
    const send = (): Promise<ApiResponse> =>
      this.client.request({ ...request, path: onServer(id, request.path) }, signal, this.own());
    return isStart ? this.start(await send()) : this.withSignIn(id, send, signal);
  }

  upload(
    path: string,
    files: { field: string; file: string }[],
    fields: Record<string, string>,
    headers: Record<string, string> | undefined,
  ): Promise<ApiResponse> {
    if (this.servers.isLeaving) return Promise.resolve(LEAVING);
    const id = this.serverFor(headers);
    if (id === null) return this.client.upload(path, files, fields, headers);
    this.servers.noteUse();
    // The files are read from the disk again when the session has to begin anew.
    return this.withSignIn(id, () =>
      this.client.upload(onServer(id, path), files, fields, headers),
    );
  }

  download(path: string, query: DownloadRequest['query'], target: string): Promise<ApiResponse> {
    if (this.servers.isLeaving) return Promise.resolve(LEAVING);
    const id = this.serverFor();
    if (id === null) return this.client.download(path, query, target);
    this.servers.noteUse();
    return this.withSignIn(id, () => this.client.download(onServer(id, path), query, target));
  }

  private own(): Record<string, string> {
    if (!this.isInUse()) return BACKGROUND;
    this.servers.noteUse();
    return {};
  }

  private async withSignIn(
    id: string,
    send: () => Promise<ApiResponse>,
    signal?: AbortSignal,
  ): Promise<ApiResponse> {
    let answer = await send();
    while (answer.status === 401) {
      const problem = problemIn(answer);
      if (problem.code !== SIGNED_OUT) break;
      if (!(await this.servers.signedInAgain(id, problem, signal))) return answer;
      answer = await send();
    }
    this.look(answer);
    return answer;
  }

  private look(answer: ApiResponse): void {
    const copyOf = answer.headers[COPY_OF];
    if (copyOf !== undefined) this.servers.noteCopy(copyOf);
    else if (answer.ok) this.servers.noteCopy(null);
  }

  private async start(answer: ApiResponse): Promise<ApiResponse> {
    this.look(answer);
    if (answer.ok) {
      const { version } = JSON.parse(new TextDecoder().decode(answer.body)) as { version: string };
      const problem = await this.servers.problemWithVersion(version);
      return problem ? withoutServer(problem) : answer;
    }
    const problem = problemIn(answer);
    // Without the engine there is no server either, and the frame already knows what to say.
    return problem.code === 'engine_not_ready' ? answer : withoutServer(problem);
  }
}

/** The answer that makes the frame show a screen of this feature in place of all others. */
function withoutServer(problem: Problem): ApiResponse {
  const status = {
    version: '',
    modules: [],
    sample_data_from: [],
    workspace: null,
    workspace_problem: {
      type: 'about:blank',
      title: 'The team server cannot be used',
      ...problem,
      code: OWN_SCREENS[problem.code] ?? ANY_OTHER,
    },
  };
  return {
    status: 200,
    ok: true,
    headers: { 'content-type': 'application/json' },
    body: new TextEncoder().encode(JSON.stringify(status)),
  };
}
