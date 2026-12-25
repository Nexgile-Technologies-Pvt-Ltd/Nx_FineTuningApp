/** Every step that needs a connection, and why (DSK-4). */
import type { Schemas } from '@nexgile/api-client';

export type Purpose = Schemas['ConnectionView']['purpose'];

export interface Step {
  step: string;
  why: string;
  /** What works without a connection. */
  offline: string;
}

/**
 * Every outgoing connection has one of these purposes, because the engine refuses any
 * other. So the list is complete, and the types fail when a purpose is added.
 */
export const STEPS: Record<Exclude<Purpose, 'local_process' | 'not_declared'>, Step> = {
  source_sync: {
    step: 'Read documents or traces from an online source',
    why: 'They are kept there.',
    offline: 'Files and folders on this computer, and everything that was read before.',
  },
  model_call: {
    step: 'Ask a hosted model',
    why: 'It runs at its provider, or on a server of yours.',
    offline: 'Models on this computer.',
  },
  model_download: {
    step: 'Load an open model',
    why: 'Its files are large, so the app loads them when you choose the model.',
    offline: 'Every model that was loaded once, or added from a folder.',
  },
  training_server: {
    step: 'Train on a GPU server',
    why: 'The training data goes there, and the weights come back.',
    offline: 'Training on this computer.',
  },
  pack_download: {
    step: 'Install an add-on pack, such as the training pack',
    why: 'It is larger than the app itself.',
    offline: 'Install the pack from a file.',
  },
  app_update: {
    step: 'Look for a new version of the app',
    why: 'New versions are published online.',
    offline: 'Install a new version from a file.',
  },
  list_update: {
    step: 'Load new prices, licence terms and retirement dates',
    why: 'Providers change them.',
    offline: 'The lists that were loaded last, with their date.',
  },
  notification: {
    step: 'Send a message by email, Slack, Teams or webhook',
    why: 'The message goes through that service.',
    offline: 'Notes on this computer.',
  },
  export: {
    step: 'Send results to another system, such as MLflow',
    why: 'That system keeps them.',
    offline: 'Save the results as a file.',
  },
};

export const PURPOSES = Object.keys(STEPS) as (keyof typeof STEPS)[];
