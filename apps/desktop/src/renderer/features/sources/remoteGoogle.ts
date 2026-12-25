/** Google Drive and Google Cloud Storage. Both sign in the same way. */
import { is, type RemoteField, type RemoteKind } from './remoteFields';

const CLIENT_ID = /^[\w-]+\.apps\.googleusercontent\.com$/;

/** What Google Cloud gives for a service account. Only its shape: the engine reads it. */
function isKeyFile(text: string): boolean {
  try {
    const found: unknown = JSON.parse(text);
    return (found as { type?: unknown } | null)?.type === 'service_account';
  } catch {
    return false;
  }
}

const signIn: readonly RemoteField[] = [
  {
    name: 'sign_in',
    label: 'Who signs in',
    hint: '',
    type: 'choice',
    options: [
      {
        value: 'key',
        label: 'The app itself, with the key file of a service account',
        hint: 'The app reads only what your administrator shared with this account. Good for a sync on a schedule.',
      },
      {
        value: 'user',
        label: 'I do, with my Google account',
        hint: 'The app reads what you may read.',
      },
    ],
  },
  {
    name: 'key_file',
    label: 'Key file',
    hint: 'Open the .json file from your administrator with a text editor, copy all of it, and paste it here. It stays in the secret store of this computer.',
    type: 'secret',
    when: is('sign_in', 'key'),
    wrong: (value) =>
      isKeyFile(value)
        ? null
        : 'Paste the whole text of the key file. It starts with “{” and ends with “}”.',
  },
  {
    name: 'client_id',
    label: 'Client ID',
    hint: 'Your administrator gives it to you. It ends with .apps.googleusercontent.com.',
    when: is('sign_in', 'user'),
    wrong: (value) =>
      CLIENT_ID.test(value)
        ? null
        : 'Enter the whole client ID. It ends with .apps.googleusercontent.com.',
  },
  {
    name: 'client_secret',
    label: 'Client secret',
    hint: 'It belongs to the client ID. It stays in the secret store of this computer.',
    type: 'secret',
    when: is('sign_in', 'user'),
    wrong: (value) => (value ? null : 'Enter the client secret.'),
  },
];

export const googleDrive: RemoteKind = {
  kind: 'google_drive',
  label: 'Google Drive',
  tellsAccess: true,
  account: 'Google',
  intro:
    'Your administrator makes an account for the app, and somebody shares a folder with it. The guide below says how. You choose the folder on the next screen.',
  fields: signIn,
  addresses: () => ['www.googleapis.com', 'oauth2.googleapis.com'],
};

export const googleStorage: RemoteKind = {
  kind: 'google_storage',
  label: 'Google Cloud Storage',
  account: 'Google',
  intro:
    'The app only needs the role “Storage Object Viewer” on one bucket. The guide below says how your administrator gives it.',
  fields: [
    ...signIn,
    {
      name: 'project',
      label: 'Project ID',
      hint: 'Only needed to choose the bucket from a list. For example claims-123456.',
      optional: true,
      when: is('sign_in', 'user'),
      wrong: (value) =>
        /^[a-z0-9.:-]{0,100}$/.test(value)
          ? null
          : 'Enter the ID of the project, not its name. It has small letters, digits and hyphens.',
    },
    {
      name: 'bucket',
      label: 'Bucket',
      hint: 'You can leave it empty and choose from a list, if you may see all buckets.',
      optional: true,
      wrong: (value) =>
        /^[a-z0-9._-]{0,222}$/.test(value)
          ? null
          : 'Enter only the name of the bucket, without “gs://” and without a path.',
    },
    {
      name: 'prefix',
      label: 'Start of the names',
      hint: 'Reads only a part of the bucket. For a folder, end with a slash, for example contracts/2026/.',
      optional: true,
    },
  ],
  addresses: () => ['storage.googleapis.com', 'oauth2.googleapis.com'],
};
