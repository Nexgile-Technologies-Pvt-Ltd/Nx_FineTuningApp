/** Words for the copies of runs in MLflow or Weights & Biases (INT-4). */
import type { Schemas } from '@nexgile/api-client';
import type { Tone } from '@nexgile/ui';

export type Target = Schemas['RunTarget'];
export type Wanted = Schemas['TargetWanted'];
export type Tool = Target['tool'];
export type Copy = Schemas['RunCopy'];
export type Parts = Schemas['RunCopyParts'];

export const TOOLS: Record<Tool, { name: string; place: string }> = {
  mlflow: { name: 'MLflow', place: 'Experiment' },
  wandb: { name: 'Weights & Biases', place: 'Project' },
};

/** What is in a copy, besides the name of the run and its state. */
export const PARTS: ReadonlyArray<{ id: keyof Parts; label: string; hint: string }> = [
  {
    id: 'settings',
    label: 'Settings',
    hint: 'The base model, the method and every number of the run file.',
  },
  {
    id: 'metrics',
    label: 'Metrics',
    hint: 'The loss and all other curves, with the same steps as here.',
  },
  {
    id: 'results',
    label: 'Results',
    hint: 'How the run ended, and how its model did in the tests. The names of test sets and categories go with them.',
  },
  {
    id: 'links',
    label: 'Links',
    hint: 'The names and IDs of the project, the model line, the datasets and the model version.',
  },
];

export function stateOf(target: Target): { tone: Tone; words: string } {
  if (!target.is_on) return { tone: 'quiet', words: 'Off' };
  if (target.problem) return { tone: 'bad', words: 'Nothing arrives at the moment' };
  return { tone: 'good', words: 'On' };
}

export function stateOfCopy(copy: Copy): { tone: Tone; words: string } {
  if (copy.is_gone) return { tone: 'quiet', words: 'Deleted there' };
  if (!copy.is_complete) return { tone: 'info', words: 'On its way' };
  if (copy.state === 'running' || copy.state === 'queued' || copy.state === 'paused') {
    return { tone: 'info', words: 'Up to the last checkpoint' };
  }
  return { tone: 'good', words: 'Complete' };
}

/** The computer in an address, for a question to the user. */
export function hostOf(address: string): string {
  try {
    return new URL(address.includes('://') ? address : `https://${address}`).host;
  } catch {
    return address;
  }
}
