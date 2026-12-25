/**
 * A model service on this computer. It speaks like OpenAI's Chat Completions, plays every model of
 * the scenario, and writes down each question. So the tests can say that a locked model was never
 * asked. All answers are made up, and nothing goes to a real provider.
 */
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import type { AddressInfo } from 'node:net';

export interface Asked {
  /** The name of the model at this service. */
  model: string;
  question: string;
  /** Whether the model had to judge an answer of another one. */
  judges: boolean;
}

const VERDICT = JSON.stringify({
  reason: 'Made up: the kind is right.',
  tries_to_influence: false,
  passed: true,
});
const KINDS: Record<string, string> = { train: 'travel', lunch: 'meals', laptop: 'equipment' };

export class Provider {
  readonly asked: Asked[] = [];
  /** While this is set, the answers to prompts wait after this many. */
  #most = Number.POSITIVE_INFINITY;
  #answered = 0;
  #waiting: (() => void)[] = [];
  readonly #server = createServer((request, response) => void this.#answer(request, response));

  async start(): Promise<string> {
    await new Promise<void>((ready) => this.#server.listen(0, '127.0.0.1', ready));
    return `http://127.0.0.1:${(this.#server.address() as AddressInfo).port}/v1`;
  }

  async stop(): Promise<void> {
    this.goOn();
    this.#server.closeAllConnections();
    await new Promise((closed) => this.#server.close(closed));
  }

  /** Answers so many prompts, and lets the next one wait. */
  holdAfter(prompts: number): void {
    this.#answered = 0;
    this.#most = prompts;
  }

  goOn(): void {
    this.#most = Number.POSITIVE_INFINITY;
    for (const next of this.#waiting.splice(0)) next();
  }

  /** The prompts that a model was asked to answer for the training data. */
  prompts(model: string): string[] {
    return this.asked
      .filter((one) => one.model === model && one.question.includes('SAMPLE prompt'))
      .map((one) => one.question);
  }

  async #answer(request: IncomingMessage, response: ServerResponse): Promise<void> {
    if (request.method === 'GET') {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({ data: [] }));
      return;
    }
    let text = '';
    for await (const part of request) text += String(part);
    const { model, messages } = JSON.parse(text) as {
      model: string;
      messages: { role: string; content: string }[];
    };
    const question = messages.at(-1)?.content ?? '';
    const judges = messages.some((it) => it.role === 'system' && it.content.includes('Decide by'));
    this.asked.push({ model, question, judges });
    if (question.includes('SAMPLE prompt')) {
      while (this.#answered >= this.#most) {
        await new Promise<void>((next) => this.#waiting.push(next));
      }
      this.#answered += 1;
    }
    const piece = (more: object) =>
      response.write(`data: ${JSON.stringify({ id: 'sample', model, ...more })}\n\n`);
    response.setHeader('Content-Type', 'text/event-stream');
    piece({
      choices: [{ index: 0, delta: { content: judges ? VERDICT : says(model, question) } }],
    });
    piece({ choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] });
    piece({ choices: [], usage: { prompt_tokens: 20, completion_tokens: 10, total_tokens: 30 } });
    response.end('data: [DONE]\n\n');
  }
}

/** The small model gets every case wrong, so that it has something to learn. */
function says(model: string, question: string): string {
  const prompt = /SAMPLE prompt (\d+)/.exec(question);
  if (prompt)
    return `Made-up answer ${prompt[1]}: a claim like this is paid within ${prompt[1]} days.`;
  if (model === 'small') return 'other';
  const word = Object.keys(KINDS).find((one) => question.includes(one));
  return KINDS[word ?? ''] ?? 'other';
}
