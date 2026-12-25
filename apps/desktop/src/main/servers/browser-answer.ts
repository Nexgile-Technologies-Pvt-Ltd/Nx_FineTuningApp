/**
 * Waits on this computer until the browser of the user comes back from the login page of a team server.
 *
 * The server sends the browser to `http://127.0.0.1:<port>/signed-in?code=…&state=…` (docs/sign-in.md).
 * Any program and any web page on this computer can call this address too, so only the answer with
 * the right `state` counts, and any other changes nothing.
 */
import { timingSafeEqual } from 'node:crypto';
import http from 'node:http';
import type { AddressInfo } from 'node:net';

import { APP_NAME } from '../folders';

const PLACE = '/signed-in';
const HEADERS = {
  'content-type': 'text/html; charset=utf-8',
  'cache-control': 'no-store',
  'content-security-policy':
    "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
  'referrer-policy': 'no-referrer',
  'x-content-type-options': 'nosniff',
  connection: 'close',
};

const page = (title: string, text: string): string => `<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${title}</title>
<style>
:root { color-scheme: light dark }
body { font: 1.1rem/1.5 system-ui, sans-serif; max-width: 34rem; margin: 20vh auto; padding: 0 1rem }
</style>
<h1>${title}</h1>
<p>${text}</p>
`;

const DONE = page('You are signed in', `You can close this page and go back to ${APP_NAME}.`);
const FAILED = page('The sign-in did not work', `${APP_NAME} says why. You can close this page.`);
const UNKNOWN = page('Nothing to do here', `Sign in from ${APP_NAME}.`);

export class BrowserAnswer {
  private state: string | null = null;
  private finish: ((code: string) => Promise<boolean>) | null = null;

  private constructor(
    private readonly server: http.Server,
    readonly port: number,
  ) {}

  static async open(): Promise<BrowserAnswer> {
    let answer: BrowserAnswer | null = null;
    const server = http.createServer((request, response) => {
      void answer?.take(request, response);
    });
    // A page that opens a connection and says nothing must not keep it.
    server.requestTimeout = 10_000;
    await new Promise<void>((resolve, reject) => {
      server.once('error', reject);
      server.listen(0, '127.0.0.1', resolve);
    });
    answer = new BrowserAnswer(server, (server.address() as AddressInfo).port);
    return answer;
  }

  /** `finish` gets the code once, and says whether the user is signed in now. */
  waitFor(state: string, finish: (code: string) => Promise<boolean>): void {
    this.state = state;
    this.finish = finish;
  }

  close(): void {
    this.finish = null;
    this.server.close();
    this.server.closeIdleConnections();
  }

  private async take(request: http.IncomingMessage, response: http.ServerResponse): Promise<void> {
    request.resume();
    const url = new URL(request.url ?? '/', 'http://127.0.0.1');
    const isHere = request.headers.host === `127.0.0.1:${this.port}`;
    const { finish } = this;
    const code = url.searchParams.get('code');
    if (
      !isHere ||
      request.method !== 'GET' ||
      url.pathname !== PLACE ||
      !code ||
      !finish ||
      !isSame(url.searchParams.get('state') ?? '', this.state ?? '')
    ) {
      response.writeHead(404, HEADERS).end(UNKNOWN);
      return;
    }
    // A browser may ask twice, and a code works once.
    this.finish = null;
    const works = await finish(code).catch(() => false);
    response.writeHead(works ? 200 : 400, HEADERS).end(works ? DONE : FAILED);
  }
}

function isSame(given: string, wanted: string): boolean {
  const [a, b] = [Buffer.from(given), Buffer.from(wanted)];
  return b.length > 0 && a.length === b.length && timingSafeEqual(a, b);
}
