/**
 * Sends requests to the engine for the window, and adds the token.
 */
import { randomUUID } from 'node:crypto';
import { createReadStream, createWriteStream } from 'node:fs';
import { stat } from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { pipeline } from 'node:stream/promises';

import {
  ALLOWED_REQUEST_HEADERS,
  type ApiRequest,
  type ApiResponse,
  type Problem,
} from '../../preload/contract';
import { diskProblem, saveWhole } from '../save-file';
import type { EngineAddress, EngineLink } from './link';

/** Answers bigger than this belong in `download`, so that they never have to fit in memory. */
const MAX_ANSWER = 64 * 1024 * 1024;

/**
 * Its own agent, so that local traffic never goes through a proxy. The shared agent of
 * Node uses the proxy settings of the environment when NODE_USE_ENV_PROXY is set.
 */
const agent = new http.Agent({ keepAlive: true });

export type EnginePath = string & { readonly checked: unique symbol };

/** Only addresses of the API pass, so the window cannot reach anything else on the engine. */
export function checkApiPath(value: string): EnginePath | null {
  if (!/^\/api\/v1\/[A-Za-z0-9\-._~!$&'()*+,;=:@%/]*$/.test(value)) return null;
  let decoded: string;
  try {
    decoded = decodeURIComponent(value);
  } catch {
    return null;
  }
  const parts = decoded.split(/[/\\]/);
  if (parts.includes('..') || parts.includes('.')) return null;
  return value as EnginePath;
}

/** These routes answer the main process alone, for example with the key for a backup. */
export function isForTheApp(value: string): boolean {
  const checked = checkApiPath(value);
  return checked !== null && decodeURIComponent(checked).startsWith('/api/v1/desktop/');
}

export function buildQuery(query: ApiRequest['query']): string {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(query ?? {})) {
    for (const item of Array.isArray(value) ? value : [value]) {
      if (item !== undefined && item !== null) params.append(name, String(item));
    }
  }
  const text = params.toString();
  return text === '' ? '' : `?${text}`;
}

function passHeaders(headers: Record<string, string> | undefined): Record<string, string> {
  const result: Record<string, string> = {};
  for (const [name, value] of Object.entries(headers ?? {})) {
    const lower = name.toLowerCase();
    if ((ALLOWED_REQUEST_HEADERS as readonly string[]).includes(lower)) result[lower] = value;
  }
  return result;
}

export function problemResponse(problem: Problem): ApiResponse {
  return {
    status: problem.status,
    ok: false,
    headers: { 'content-type': 'application/problem+json' },
    body: new TextEncoder().encode(JSON.stringify(problem)),
  };
}

const NOT_READY: Problem = {
  status: 503,
  code: 'engine_not_ready',
  title: 'The engine is not running',
  detail: 'The part of the app that does the work is starting or has stopped.',
  next_step: 'Wait a moment. The app starts it again by itself.',
};

function openRequest(
  address: EngineAddress,
  method: string,
  target: string,
  headers: Record<string, string | number>,
  signal: AbortSignal | undefined,
): http.ClientRequest {
  return http.request({
    agent,
    host: '127.0.0.1',
    port: address.port,
    method,
    path: target,
    headers: { ...headers, authorization: `Bearer ${address.token}` },
    ...(signal ? { signal } : {}),
  });
}

function waitForAnswer(request: http.ClientRequest): Promise<http.IncomingMessage> {
  return new Promise((resolve, reject) => {
    request.once('response', resolve);
    request.once('error', reject);
  });
}

function answerHeaders(message: http.IncomingMessage): Record<string, string> {
  const headers: Record<string, string> = {};
  for (const [name, value] of Object.entries(message.headers)) {
    if (value !== undefined) headers[name] = Array.isArray(value) ? value.join(', ') : value;
  }
  return headers;
}

async function readAnswer(message: http.IncomingMessage): Promise<ApiResponse> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of message as AsyncIterable<Buffer>) {
    size += chunk.length;
    if (size > MAX_ANSWER) {
      message.destroy();
      return problemResponse({
        status: 502,
        code: 'answer_too_large',
        detail: `The answer is larger than ${MAX_ANSWER / 1024 / 1024} MB.`,
        next_step: 'Ask for a smaller part, or save it to a file.',
      });
    }
    chunks.push(chunk);
  }
  const status = message.statusCode ?? 502;
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: answerHeaders(message),
    body: new Uint8Array(Buffer.concat(chunks)),
  };
}

export class EngineClient {
  constructor(private readonly link: EngineLink) {}

  /** `own` are headers of the main process. The window cannot set them. */
  async request(
    request: ApiRequest,
    signal?: AbortSignal,
    own: Record<string, string> = {},
  ): Promise<ApiResponse> {
    return this.withEngine(request.path, async (address, checkedPath) => {
      const headers: Record<string, string | number> = { ...passHeaders(request.headers), ...own };
      let body: string | Uint8Array | undefined = request.body;
      if (request.json !== undefined) {
        body = JSON.stringify(request.json);
        headers['content-type'] = 'application/json';
      }
      if (body !== undefined) headers['content-length'] = Buffer.byteLength(body);
      const target = checkedPath + buildQuery(request.query);
      const outgoing = openRequest(address, request.method ?? 'GET', target, headers, signal);
      const answer = waitForAnswer(outgoing);
      outgoing.end(body);
      return readAnswer(await answer);
    });
  }

  /** Streams files as `multipart/form-data`. */
  async upload(
    apiPath: string,
    files: { field: string; file: string }[],
    fields: Record<string, string>,
    extraHeaders: Record<string, string> | undefined,
  ): Promise<ApiResponse> {
    return this.withEngine(apiPath, async (address, checkedPath) => {
      const boundary = `nx-${randomUUID()}`;
      const parts: { head: Buffer; file?: string; size: number }[] = [];
      for (const [name, value] of Object.entries(fields)) {
        const head = Buffer.from(
          `--${boundary}\r\nContent-Disposition: form-data; name="${quote(name)}"\r\n\r\n${value}\r\n`,
        );
        parts.push({ head, size: head.length });
      }
      for (const { field, file } of files) {
        const head = Buffer.from(
          `--${boundary}\r\nContent-Disposition: form-data; name="${quote(field)}"; ` +
            `filename="${quote(path.basename(file))}"\r\nContent-Type: application/octet-stream\r\n\r\n`,
        );
        const { size } = await stat(file);
        parts.push({ head, file, size: head.length + size + 2 });
      }
      const tail = Buffer.from(`--${boundary}--\r\n`);
      const length = parts.reduce((sum, part) => sum + part.size, tail.length);

      const outgoing = openRequest(
        address,
        'POST',
        checkedPath,
        {
          ...passHeaders(extraHeaders),
          'content-type': `multipart/form-data; boundary=${boundary}`,
          'content-length': length,
        },
        undefined,
      );
      const answer = waitForAnswer(outgoing);
      // When the engine answers early, for example "too large", the rest is not sent.
      const sending = pipeline(async function* () {
        for (const part of parts) {
          yield part.head;
          if (part.file !== undefined) {
            yield* createReadStream(part.file) as AsyncIterable<Buffer>;
            yield Buffer.from('\r\n');
          }
        }
        yield tail;
      }, outgoing);
      sending.catch(() => {});
      return readAnswer(await answer);
    });
  }

  /** Saves an answer to a file. The file appears under its name only when it is complete. */
  async download(
    apiPath: string,
    query: ApiRequest['query'],
    target: string,
  ): Promise<ApiResponse> {
    return this.withEngine(apiPath, async (address, checkedPath) => {
      const outgoing = openRequest(address, 'GET', checkedPath + buildQuery(query), {}, undefined);
      const answer = waitForAnswer(outgoing);
      outgoing.end();
      const message = await answer;
      const status = message.statusCode ?? 502;
      if (status < 200 || status >= 300) return readAnswer(message);

      try {
        await saveWhole(target, (partial) =>
          pipeline(message, createWriteStream(partial, { flags: 'wx' })),
        );
      } catch (error) {
        if (!message.complete) throw error;
        return problemResponse(diskProblem(error));
      }
      return { status, ok: true, headers: answerHeaders(message), body: new Uint8Array() };
    });
  }

  /** An answer that is read piece by piece. Without the start of one, the problem. */
  async open(
    apiPath: string,
    query: ApiRequest['query'],
    signal: AbortSignal,
  ): Promise<http.IncomingMessage | ApiResponse> {
    let opened: http.IncomingMessage | null = null;
    const answer = await this.withEngine(apiPath, async (address, checkedPath) => {
      const target = checkedPath + buildQuery(query);
      const outgoing = openRequest(address, 'GET', target, {}, signal);
      const waiting = waitForAnswer(outgoing);
      outgoing.end();
      const message = await waiting;
      const status = message.statusCode ?? 502;
      if (status < 200 || status >= 300) return readAnswer(message);
      opened = message;
      return { status, ok: true, headers: answerHeaders(message), body: new Uint8Array() };
    });
    return opened ?? answer;
  }

  private async withEngine(
    apiPath: string,
    run: (address: EngineAddress, checkedPath: EnginePath) => Promise<ApiResponse>,
  ): Promise<ApiResponse> {
    const checkedPath = checkApiPath(apiPath);
    if (!checkedPath) {
      return problemResponse({
        status: 400,
        code: 'invalid_path',
        detail: 'The screen asked for an address that is not part of the API.',
        next_step: 'Report this as a fault in the app.',
      });
    }
    const address = this.link.address();
    if (!address) return problemResponse(NOT_READY);
    try {
      return await run(address, checkedPath);
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === 'ABORT_ERR') {
        return problemResponse({
          status: 499,
          code: 'request_cancelled',
          detail: 'The request was cancelled.',
          next_step: 'Nothing to do.',
        });
      }
      if (code === 'ENOENT' || code === 'EACCES' || code === 'EPERM') {
        return problemResponse(diskProblem(error));
      }
      return problemResponse(NOT_READY);
    }
  }
}

function quote(name: string): string {
  // The way browsers write names in a form (WHATWG HTML, "multipart/form-data").
  return name.replace(/\r/g, '%0D').replace(/\n/g, '%0A').replace(/"/g, '%22');
}
