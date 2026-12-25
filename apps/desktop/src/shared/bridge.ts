/** The only calls that a screen can make to the main process. */

export interface EngineRequest {
  method: string;
  /** Path and query, always below `/api/v1/`. */
  path: string;
  body: string | null;
}

export interface EngineResponse {
  status: number;
  contentType: string;
  body: string;
}

export interface Bridge {
  /** Send a request to the engine. The main process adds the address and the token. */
  request(request: EngineRequest): Promise<EngineResponse>;
}

export const REQUEST_CHANNEL = 'nx:engine-request';
export const API_PREFIX = '/api/v1/';
