import { API_PREFIX, type EngineRequest, type EngineResponse } from '../shared/bridge';

const METHODS = new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE']);

export interface EngineAddress {
  url: string;
  token: string;
}

/**
 * Where the engine runs. `nx dev` starts it and passes the address.
 * Starting the engine that ships inside the app is task E03.2.
 */
export function engineFromEnvironment(env: NodeJS.ProcessEnv): EngineAddress {
  const url = env.NX_ENGINE_URL;
  const token = env.NX_ENGINE_TOKEN;
  if (!url || !token) {
    throw new Error(
      'NX_ENGINE_URL and NX_ENGINE_TOKEN are not set. Start the app with `uv run nx dev`.',
    );
  }
  return { url, token };
}

/** Pass a screen's request on to the engine, and nowhere else. */
export async function forward(
  engine: EngineAddress,
  request: EngineRequest,
): Promise<EngineResponse> {
  const target = new URL(request.path, engine.url);
  if (target.origin !== new URL(engine.url).origin || !target.pathname.startsWith(API_PREFIX)) {
    throw new Error("A screen asked for an address outside the engine's API.");
  }
  if (!METHODS.has(request.method)) {
    throw new Error('A screen used a method that the engine does not have.');
  }
  const response = await fetch(target, {
    method: request.method,
    headers: { Authorization: `Bearer ${engine.token}`, 'Content-Type': 'application/json' },
    body: request.body,
    redirect: 'error',
  });
  return {
    status: response.status,
    contentType: response.headers.get('content-type') ?? '',
    body: await response.text(),
  };
}
