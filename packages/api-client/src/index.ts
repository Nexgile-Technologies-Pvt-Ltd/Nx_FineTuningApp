/**
 * The typed client for the engine.
 *
 * The types come from the engine's OpenAPI description. When a route changes, the screens that use it stop
 * passing the type check.
 */
import createFetchClient, { type Client } from 'openapi-fetch';
import type { components, paths } from '../generated/schema';

export type { components, paths } from '../generated/schema';

/** Every data type of the API by name, for example `Schemas["Greeting"]`. */
export type Schemas = components['schemas'];

/** An error from the engine. It always has a stable code, a plain sentence and a next step. */
export type Problem = Schemas['Problem'];

export type EngineClient = Client<paths>;

/** Thrown by `unwrap` when the engine refuses or fails. The shared components show it as it is. */
export class EngineError extends Error {
  readonly problem: Problem;

  constructor(problem: Problem) {
    super(problem.detail);
    this.name = 'EngineError';
    this.problem = problem;
  }

  get code(): string {
    return this.problem.code;
  }
}

/** Create a client. `send` carries each request to the engine: through the desktop bridge, or over HTTP. */
export function createClient(
  send: (request: Request) => Promise<Response>,
  baseUrl: string,
): EngineClient {
  return createFetchClient<paths>({ baseUrl, fetch: send });
}

/** Return the data of an answer, or throw an `EngineError`. */
export async function unwrap<Data>(
  answer: Promise<{ data?: Data; error?: unknown; response: Response }>,
): Promise<Data> {
  const { data, error, response } = await answer;
  if (response.ok) {
    return data as Data;
  }
  throw new EngineError(isProblem(error) ? error : unreadable(response.status));
}

function isProblem(value: unknown): value is Problem {
  return typeof value === 'object' && value !== null && 'code' in value && 'next_step' in value;
}

function unreadable(status: number): Problem {
  return {
    type: 'about:blank',
    title: 'Something went wrong',
    status,
    code: 'unreadable_answer',
    detail: 'The engine gave an answer that the app cannot read.',
    next_step: 'Try again. If it happens again, restart the app.',
  };
}
