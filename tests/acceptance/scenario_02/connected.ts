/** The engine with one address outside of this computer, for `connection.scenario.ts`. See `connected_engine.py`. */
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { withEngine } from '../support/own-engine';
import { LOG } from './offline';

// `connected_engine.py` writes there where its made-up servers are.
process.env.NX_OUTSIDE ??= `${LOG}-outside`;
const OUTSIDE = process.env.NX_OUTSIDE;

export interface Outside {
  /** A place that offers a model, as Hugging Face does. */
  hub: string;
  repository: string;
  /** A service that writes questions and answers, as OpenAI does. */
  writer: string;
  /** Whether the engine can have a wrong clock. */
  clock: boolean;
}

export const NO_CABLE = 'only on Linux can a test cut the network of the app and of nothing else';

const inside = withEngine(new URL('connected_engine.py', import.meta.url), {
  'the world outside':
    'one made-up address inside this computer, with a model to download and a service that writes questions and answers',
});

export const test = inside.extend<{ outside: Outside }>({
  outside: async ({ evidence }, use) => {
    evidence.notRun(NO_CABLE, !existsSync(OUTSIDE));
    await use(JSON.parse(await readFile(OUTSIDE, 'utf8')) as Outside);
  },
});
