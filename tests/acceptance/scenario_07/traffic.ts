/** Sends requests to the gateway as an agent does, and counts who answered. */

export interface Agent {
  /** The base address that the app gives to the agent, up to and with `/v1`. */
  address: string;
  key: string;
}

export interface Answer {
  /** The stand-in model that answered, or null when the caller got an error. */
  model: string | null;
  status: number;
  error: string | null;
  conversation: string;
}

export async function ask(
  agent: Agent,
  conversation: string,
  options: { stream?: boolean } = {},
): Promise<Answer> {
  const failed = (status: number, error: string): Answer => ({
    model: null,
    status,
    error,
    conversation,
  });
  try {
    const response = await fetch(`${agent.address}/chat/completions`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${agent.key}`,
        'content-type': 'application/json',
        'x-nx-conversation': conversation,
      },
      body: JSON.stringify({
        model: 'auto',
        messages: [{ role: 'user', content: 'A made-up question' }],
        stream: options.stream ?? false,
      }),
    });
    const text = await response.text();
    if (!response.ok) return failed(response.status, JSON.parse(text).error?.code ?? text);
    const said = options.stream ? streamed(text) : JSON.parse(text).choices[0].message.content;
    const models = new Set<string>(said.trim().split(' '));
    // A mix would mean that the model changed in the middle of an answer.
    if (models.size !== 1) return failed(response.status, `mixed or empty answer: ${said}`);
    return { model: [...models][0] ?? null, status: response.status, error: null, conversation };
  } catch (error) {
    return failed(0, String(error));
  }
}

function streamed(text: string): string {
  const lines = text.split('\n').filter((line) => line.startsWith('data: '));
  if (lines.at(-1) !== 'data: [DONE]') throw new Error('the stream ended too early');
  return lines
    .slice(0, -1)
    .map((line) => JSON.parse(line.slice('data: '.length)).choices[0]?.delta.content ?? '')
    .join('');
}

/** Requests that never stop until `stop()`, from several callers at once. */
export class SteadyTraffic {
  readonly answers: Answer[] = [];
  private running = true;
  private readonly callers: Promise<void>[];

  constructor(agent: Agent, callers = 8) {
    let next = 0;
    this.callers = Array.from({ length: callers }, async () => {
      while (this.running) {
        next += 1;
        // Every fifth answer is streamed, and each conversation has three requests.
        const conversation = `conversation-${Math.floor(next / 3)}`;
        const answer = await ask(agent, conversation, { stream: next % 5 === 0 });
        this.answers.push(answer);
        // An error can come at once. Without a pause nothing else in this process would get a turn.
        if (answer.error) await new Promise((done) => setTimeout(done, 20));
      }
    });
  }

  /** Waits until this many more answers have arrived, and returns them. */
  async more(count: number): Promise<Answer[]> {
    const from = this.answers.length;
    while (this.answers.length < from + count) await new Promise((done) => setTimeout(done, 10));
    return this.answers.slice(from, from + count);
  }

  async stop(): Promise<Answer[]> {
    this.running = false;
    await Promise.all(this.callers);
    return this.answers;
  }
}

/** How many answers came from each model. Errors are under `error`. */
export function count(answers: readonly Answer[]): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const answer of answers) {
    const name = answer.model ?? 'error';
    counts[name] = (counts[name] ?? 0) + 1;
  }
  return counts;
}
