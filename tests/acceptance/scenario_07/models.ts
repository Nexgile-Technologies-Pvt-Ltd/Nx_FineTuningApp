/**
 * Stand-in model servers. They speak the OpenAI format, and every answer is made up: it is the
 * name of the server, so a test can see who answered.
 */
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import type { AddressInfo } from 'node:net';

export interface StandInModel {
  name: string;
  /** The address for the app, up to and with `/v1`. */
  url: string;
  /** Requests that arrived. */
  received: number;
  /** While true, the server answers every request with an error 500. */
  broken: boolean;
  /** Milliseconds between two pieces of a streamed answer. */
  pieceEvery: number;
  close(): Promise<void>;
}

const PIECES = 5;

export async function startModel(name: string): Promise<StandInModel> {
  const server = createServer((request, response) => {
    void answer(request, response).catch(() => response.destroy());
  });
  await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
  const model: StandInModel = {
    name,
    url: `http://127.0.0.1:${(server.address() as AddressInfo).port}/v1`,
    received: 0,
    broken: false,
    pieceEvery: 0,
    close: () =>
      new Promise((done) => {
        server.close(() => done());
        server.closeAllConnections();
      }),
  };

  async function answer(request: IncomingMessage, response: ServerResponse): Promise<void> {
    const parts: Buffer[] = [];
    for await (const part of request) parts.push(part as Buffer);
    if (request.method === 'GET') {
      json(response, 200, { object: 'list', data: [{ id: name, object: 'model' }] });
      return;
    }
    model.received += 1;
    if (model.broken) {
      json(response, 500, { error: { message: 'Made-up failure for this test', code: 'planted' } });
      return;
    }
    const { stream } = JSON.parse(Buffer.concat(parts).toString('utf8')) as { stream?: boolean };
    const base = { id: 'made-up', created: 0, model: name };
    const usage = { prompt_tokens: 12, completion_tokens: PIECES, total_tokens: 12 + PIECES };
    if (!stream) {
      const message = { role: 'assistant', content: name };
      const choices = [{ index: 0, message, finish_reason: 'stop' }];
      json(response, 200, { ...base, object: 'chat.completion', choices, usage });
      return;
    }
    response.writeHead(200, { 'content-type': 'text/event-stream' });
    const send = (content: string, finish_reason: string | null) => {
      const choices = [{ index: 0, delta: { content }, finish_reason }];
      const chunk = { ...base, object: 'chat.completion.chunk', choices };
      response.write(`data: ${JSON.stringify(chunk)}\n\n`);
    };
    for (let piece = 1; piece <= PIECES; piece += 1) {
      send(`${name} `, piece === PIECES ? 'stop' : null);
      await new Promise((done) => setTimeout(done, model.pieceEvery));
    }
    response.end('data: [DONE]\n\n');
  }

  return model;
}

function json(response: ServerResponse, status: number, body: unknown): void {
  response.writeHead(status, { 'content-type': 'application/json' });
  response.end(JSON.stringify(body));
}
