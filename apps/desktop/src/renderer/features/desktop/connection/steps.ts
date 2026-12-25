/** Every step that needs a connection, and why (DSK-4). */
import type { Schemas } from '@nexgile/api-client';

export type Purpose = Schemas['ConnectionView']['purpose'];

export interface Step {
  step: string;
  why: string;
  /** What works without a connection. */
  offline: string;
}

/** On this computer, or not known. They are no reason to connect. */
type NoStep = 'local_process' | 'not_declared';
/** The engine has them already, and its description of the API follows (#20). */
type Announced = 'identity_provider' | 'team_server' | 'tickets' | 'vault' | 'document_reading';

/**
 * Every outgoing connection has one of these purposes, because the engine refuses any
 * other. So the list is complete, and the types fail when a purpose is added.
 */
export const STEPS: Record<Exclude<Purpose, NoStep> | Announced, Step> = {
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
  document_reading: {
    step: 'Read documents with a server of your company',
    why: 'That server turns them into text.',
    offline: 'The readers that are built into the app.',
  },
  team_server: {
    step: 'Work on a team server',
    why: 'The projects of the team are there.',
    offline: 'Workspaces on this computer, and the pages of the server that you opened last.',
  },
  identity_provider: {
    step: 'Sign people in to a team server',
    why: 'The login service of the company knows who they are.',
    offline: 'The app on this computer needs no login.',
  },
  tickets: {
    step: 'Ask for an approval in ServiceNow or Jira',
    why: 'The request goes through that system.',
    offline: 'Approvals in the app.',
  },
  vault: {
    step: 'Read a password from the vault of your company',
    why: 'The app keeps only the place of it, never the value.',
    offline: 'Passwords that you save in the app.',
  },
};

export const PURPOSES = Object.keys(STEPS) as (keyof typeof STEPS)[];
