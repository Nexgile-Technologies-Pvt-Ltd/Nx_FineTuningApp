/**
 * The models of this scenario: a small server on this computer that speaks like OpenAI's Chat
 * Completions. It plays the teacher, the untuned student and the trained one, and writes down each
 * question. All answers are made up. A line of the project has a plan, see `PLANS`: how many of
 * the 120 test cases each model gets right, and what the teacher writes for the student.
 */
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import type { AddressInfo } from 'node:net';

/** What our made-up service calls the models. Every other name is a trained version. */
export const TEACHER = 'large';
export const STUDENT = 'small';

export const CASES = 120;
export const PROMPTS = 40;

export interface Plan {
  /** Right answers in the test, of 120. */
  teacher: number;
  untuned: number;
  distilled: number;
  /** The prompts that the teacher declines, of 40. */
  declined: number;
}

export const PLANS = {
  Motor: { teacher: 114, untuned: 42, distilled: 96, declined: 4 },
  Travel: { teacher: 98, untuned: 97, distilled: 0, declined: 0 },
  Home: { teacher: 114, untuned: 42, distilled: 80, declined: 21 },
  Health: { teacher: 114, untuned: 60, distilled: 24, declined: 0 },
} satisfies Record<string, Plan>;
export type LineName = keyof typeof PLANS;

export interface Asked {
  model: string;
  question: string;
}

const THINGS = [
  { thing: 'train ride', kind: 'travel' },
  { thing: 'lunch with a customer', kind: 'meals' },
  { thing: 'laptop bag', kind: 'equipment' },
];

/** A made-up test set. The answer beside a question is for the test, and no model learns from it. */
export function sampleCases(line: LineName) {
  return Array.from({ length: CASES }, (_, index) => {
    const { thing, kind } = THINGS[index % THINGS.length] as (typeof THINGS)[number];
    return {
      question: `SAMPLE ${line} claim ${index}: one ${thing} for ${20 + index} euros. Which kind is it?`,
      reference: kind,
      slice: kind,
      critical: false,
      blind: false,
      history: [],
      passages: [],
      importance: 'normal' as const,
    };
  });
}

/** Made-up questions, and nothing else: no answer stands beside them. */
export const samplePrompts = (line: LineName): string[] =>
  Array.from(
    { length: PROMPTS },
    (_, index) => `SAMPLE ${line} prompt ${index}: which kind of cost is claim number ${index}?`,
  );

export class Models {
  readonly asked: Asked[] = [];
  readonly #server = createServer((request, response) => void this.#answer(request, response));

  async start(): Promise<string> {
    await new Promise<void>((ready) => this.#server.listen(0, '127.0.0.1', ready));
    return `http://127.0.0.1:${(this.#server.address() as AddressInfo).port}/v1`;
  }

  async stop(): Promise<void> {
    this.#server.closeAllConnections();
    await new Promise((closed) => this.#server.close(closed));
  }

  /** The questions of the prompts of a line that anybody was asked. */
  prompts(line: LineName): Asked[] {
    return this.asked.filter((one) => one.question.includes(`SAMPLE ${line} prompt`));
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
      messages: { content: string }[];
    };
    const question = messages.at(-1)?.content ?? '';
    this.asked.push({ model, question });
    const piece = (more: object) =>
      response.write(`data: ${JSON.stringify({ id: 'sample', model, ...more })}\n\n`);
    response.setHeader('Content-Type', 'text/event-stream');
    piece({ choices: [{ index: 0, delta: { content: says(model, question) } }] });
    piece({ choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] });
    piece({ choices: [], usage: { prompt_tokens: 200, completion_tokens: 50, total_tokens: 250 } });
    response.end('data: [DONE]\n\n');
  }
}

function says(model: string, question: string): string {
  const [, line, what, digits] = /SAMPLE (\w+) (claim|prompt) (\d+)/.exec(question) ?? [];
  if (!line || !(line in PLANS)) return 'A made-up answer.';
  const plan = PLANS[line as LineName];
  const number = Number(digits);
  if (what === 'prompt') {
    if (number < plan.declined) return "I'm sorry, but I can't help with that.";
    return `Made-up answer ${number}: claim number ${number} is a cost of kind ${number % 7}.`;
  }
  const right =
    model === TEACHER ? plan.teacher : model === STUDENT ? plan.untuned : plan.distilled;
  // Spread over the kinds, and the same cases first for every model.
  if (number >= right) return 'other';
  return THINGS[number % THINGS.length]?.kind ?? 'other';
}
