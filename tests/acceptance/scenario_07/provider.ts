/**
 * A stand-in for the provider of a large model. It speaks the OpenAI format, and every answer is
 * made up: it is the word “frontier”, so a test can see who answered.
 */
import { createServer, type ServerResponse } from 'node:http';
import type { AddressInfo } from 'node:net';

export interface Provider {
  /** The address for the app, up to and with `/v1`. */
  url: string;
  port: number;
  /** Questions that arrived. */
  received: number;
  close(): Promise<void>;
}

export async function startProvider(): Promise<Provider> {
  const server = createServer(async (request, response) => {
    const parts: Buffer[] = [];
    for await (const part of request) parts.push(part as Buffer);
    if (request.method === 'GET') {
      json(response, { object: 'list', data: [{ id: 'frontier', object: 'model' }] });
      return;
    }
    provider.received += 1;
    const { stream } = JSON.parse(Buffer.concat(parts).toString('utf8')) as { stream?: boolean };
    const base = { id: 'made-up', created: 0, model: 'frontier' };
    if (!stream) {
      const message = { role: 'assistant', content: 'frontier' };
      const usage = { prompt_tokens: 12, completion_tokens: 1, total_tokens: 13 };
      const choices = [{ index: 0, message, finish_reason: 'stop' }];
      json(response, { ...base, object: 'chat.completion', choices, usage });
      return;
    }
    const choices = [{ index: 0, delta: { content: 'frontier ' }, finish_reason: 'stop' }];
    response.writeHead(200, { 'content-type': 'text/event-stream' });
    const chunk = { ...base, object: 'chat.completion.chunk', choices };
    response.end(`data: ${JSON.stringify(chunk)}\n\ndata: [DONE]\n\n`);
  });
  await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
  const { port } = server.address() as AddressInfo;
  const provider: Provider = {
    url: `http://127.0.0.1:${port}/v1`,
    port,
    received: 0,
    close: () =>
      new Promise((done) => {
        server.close(() => done());
        server.closeAllConnections();
      }),
  };
  return provider;
}

function json(response: ServerResponse, body: unknown): void {
  response.writeHead(200, { 'content-type': 'application/json' });
  response.end(JSON.stringify(body));
}
