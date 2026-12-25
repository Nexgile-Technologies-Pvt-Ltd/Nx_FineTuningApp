/** What each kind of source on another computer has to know, in the words of its form. */
import type { Schemas } from '@nexgile/api-client';
import { confluence } from './remoteConfluence';
import {
  both,
  field,
  is,
  onlyComputer,
  type RemoteField,
  type RemoteKind,
  type Values,
} from './remoteFields';
import { googleDrive, googleStorage } from './remoteGoogle';
import { fileShare } from './remoteShare';

export type { RemoteKind, Values } from './remoteFields';

type Source = Schemas['SourceInfo'];

const SHAREPOINT_SITE = /^(https:\/\/)?[a-z0-9-]+\.sharepoint\.com(\/|$)/i;
const CLIENT_ID = /^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

const sharepoint: RemoteKind = {
  kind: 'sharepoint',
  label: 'SharePoint',
  tellsAccess: true,
  account: 'Microsoft',
  intro:
    'Your administrator registers the app once in Microsoft Entra and gives you two IDs. The guide below says how.',
  fields: [
    {
      name: 'site',
      label: 'Address of the site',
      hint: 'As in the browser, for example https://contoso.sharepoint.com/sites/Claims.',
      wrong: (value) =>
        SHAREPOINT_SITE.test(value)
          ? null
          : 'Enter the address of a SharePoint site, for example https://contoso.sharepoint.com/sites/Claims.',
    },
    {
      name: 'tenant',
      label: 'Tenant ID',
      hint: 'Also called directory ID. It is on the overview page of the app registration.',
      wrong: (value) => (value ? null : 'Enter the tenant ID.'),
    },
    {
      name: 'client_id',
      label: 'Client ID',
      hint: 'Also called application ID. It is on the same page.',
      wrong: (value) =>
        CLIENT_ID.test(value)
          ? null
          : 'Enter the client ID. It has 32 letters and numbers in five groups.',
    },
    {
      name: 'sign_in',
      label: 'Who signs in',
      hint: '',
      type: 'choice',
      options: [
        {
          value: 'app',
          label: 'The app itself',
          hint: 'With a client secret. The app reads only the sites that your administrator chose.',
        },
        {
          value: 'user',
          label: 'I do, with my Microsoft account',
          hint: 'The app reads what you may read. After some weeks you may have to sign in again.',
        },
      ],
    },
    {
      name: 'client_secret',
      label: 'Client secret',
      hint: 'The value of the secret, not its ID. It stays in the secret store of this computer.',
      type: 'secret',
      when: (values) => values['sign_in'] === 'app',
      wrong: (value) => (value ? null : 'Enter the client secret.'),
    },
  ],
  addresses: ({ site = '' }) => {
    const host = /^(?:https:\/\/)?([^/\s]+)/i.exec(site.trim())?.[1];
    return [
      SHAREPOINT_SITE.test(site.trim()) && host ? host.toLowerCase() : 'your SharePoint site',
      'graph.microsoft.com',
      'login.microsoftonline.com',
    ];
  },
};

const REGION = /^[a-z0-9-]{2,40}$/;
const BUCKET = /^[A-Za-z0-9._-]{1,255}$/;
const ROLE = /^arn:[\w-]+:iam::\d{12}:role\/\S+$/;

export const s3: RemoteKind = {
  kind: 's3',
  label: 'Amazon S3, or a store that works like it',
  intro:
    'The app needs two rights: to list the names in the bucket, and to read the files. The guide below has a policy to copy.',
  fields: [
    {
      name: 'store',
      label: 'Which store',
      hint: '',
      type: 'choice',
      options: [
        { value: 'amazon', label: 'Amazon S3', hint: '' },
        {
          value: 'inside',
          label: 'A store in our own network',
          hint: 'For example MinIO or Ceph on a server of your company.',
        },
        {
          value: 'internet',
          label: 'A store of another company',
          hint: 'For example Cloudflare R2.',
        },
      ],
    },
    {
      name: 'address',
      label: 'Address of the store',
      hint: 'For example https://minio.company.example:9000. Without the name of the bucket.',
      when: is('store', 'inside', 'internet'),
      wrong: (value) =>
        onlyComputer(value)
          ? null
          : 'Enter an address without a path, for example https://minio.company.example:9000.',
    },
    {
      name: 'region',
      label: 'Region of the bucket',
      hint: 'For example eu-central-1. It is in the list of buckets at Amazon.',
      when: is('store', 'amazon'),
      wrong: (value) =>
        REGION.test(value) ? null : 'Enter the region of the bucket, for example eu-central-1.',
    },
    {
      name: 'region',
      label: 'Region',
      hint: 'Most other stores need none.',
      optional: true,
      when: is('store', 'inside', 'internet'),
      wrong: (value) =>
        !value || REGION.test(value) ? null : 'A region has small letters, digits and hyphens.',
    },
    {
      name: 'sign_in',
      label: 'How the app signs in',
      hint: '',
      type: 'choice',
      options: [
        {
          value: 'keys',
          label: 'With an access key',
          hint: 'Good for a sync on a schedule, without a person.',
        },
        {
          value: 'profile',
          label: 'With a profile of the AWS command line',
          hint: 'It is on this computer already, also with single sign-on.',
        },
      ],
    },
    {
      name: 'key_id',
      label: 'Access key ID',
      hint: 'The first part of the key. At Amazon it starts with AKIA.',
      when: is('sign_in', 'keys'),
      wrong: (value) => (/^\S{3,128}$/.test(value) ? null : 'Enter the access key ID.'),
    },
    {
      name: 'secret_key',
      label: 'Secret access key',
      hint: 'The second part. It stays in the secret store of this computer.',
      type: 'secret',
      when: is('sign_in', 'keys'),
      wrong: (value) => (value ? null : 'Enter the secret access key.'),
    },
    {
      name: 'profile',
      label: 'Name of the profile',
      hint: 'As in the file “config” in the folder “.aws”, for example default.',
      when: is('sign_in', 'profile'),
      wrong: (value) => (value ? null : 'Enter the name of the profile.'),
    },
    {
      name: 'role',
      label: 'Role to take',
      hint: 'Its ARN, when your administrator gave you one. For example arn:aws:iam::123456789012:role/reader.',
      optional: true,
      when: is('store', 'amazon'),
      wrong: (value) =>
        !value || ROLE.test(value)
          ? null
          : 'Enter the whole ARN of the role. It starts with “arn:”.',
    },
    {
      name: 'external_id',
      label: 'External ID',
      hint: 'Only when the role asks for one.',
      optional: true,
      when: both(is('store', 'amazon'), (values) => Boolean(values['role']?.trim())),
    },
    {
      name: 'bucket',
      label: 'Bucket',
      hint: 'You can leave it empty and choose from a list, if you may see all buckets.',
      optional: true,
      wrong: (value) =>
        !value || BUCKET.test(value) ? null : 'Enter only the name of the bucket, without a path.',
    },
    {
      name: 'prefix',
      label: 'Start of the names',
      hint: 'Reads only a part of the bucket. For a folder, end with a slash, for example contracts/2026/.',
      optional: true,
    },
  ],
  addresses: ({ store = '', address = '', region = '', role = '' }) => {
    if (store !== 'amazon') {
      const url = onlyComputer(address.trim());
      // As the engine names it: with the port, when it is not the usual one of https.
      const port = url?.protocol === 'http:' && !url.port ? ':80' : '';
      return [url ? `${url.host}${port}` : 'your store'];
    }
    const place = region.trim();
    if (!REGION.test(place)) return ['Amazon S3 in your region'];
    const end = `${place}.${awsDomain(place)}`;
    return [`s3.${end}`, ...(role.trim() ? [`sts.${end}`] : [])];
  },
};

/** The parts of the world where Amazon has other names. */
function awsDomain(region: string): string {
  if (region.startsWith('cn-')) return 'amazonaws.com.cn';
  return region.startsWith('eusc-') ? 'amazonaws.eu' : 'amazonaws.com';
}

const ACCOUNT = /^[a-z0-9]{3,24}$/;
const BLOB_HOST = /^[a-z0-9]{3,24}\.([a-z0-9-]+\.)*blob\.[a-z0-9.-]+$/;

/** The computer of a storage account, from its name or its address. */
function blobHost(text: string): string | null {
  const typed = text.trim();
  if (ACCOUNT.test(typed)) return `${typed}.blob.core.windows.net`;
  const url = onlyComputer(typed.includes('://') ? typed : `https://${typed}`);
  return url?.protocol === 'https:' && BLOB_HOST.test(url.host) ? url.host : null;
}

const byMicrosoft = is('sign_in', 'app', 'user');

export const azureBlob: RemoteKind = {
  kind: 'azure_blob',
  label: 'Azure Blob Storage',
  account: 'Microsoft',
  intro:
    'The app only needs the right to list and to read one container. The guide below says how your administrator gives it.',
  fields: [
    {
      name: 'account',
      label: 'Storage account',
      hint: 'Its name, or its address, for example https://contosoclaims.blob.core.windows.net.',
      wrong: (value) =>
        blobHost(value)
          ? null
          : 'Enter the name of the storage account. It has only small letters and digits.',
    },
    {
      name: 'sign_in',
      label: 'How the app signs in',
      hint: '',
      type: 'choice',
      options: [
        {
          value: 'user',
          label: 'I do, with my Microsoft account',
          hint: 'The app reads what you may read. After some weeks you may have to sign in again.',
        },
        {
          value: 'app',
          label: 'The app itself, with a client secret',
          hint: 'Good for a sync on a schedule, without a person.',
        },
        {
          value: 'signature',
          label: 'With a shared access signature (SAS token)',
          hint: 'It names what the app may do, and until when.',
        },
        {
          value: 'key',
          label: 'With an access key of the storage account',
          hint: 'Such a key opens everything in the account, writing too. Better take another way.',
        },
      ],
    },
    { ...field(sharepoint, 'tenant'), when: byMicrosoft },
    { ...field(sharepoint, 'client_id'), when: byMicrosoft },
    { ...field(sharepoint, 'client_secret'), when: is('sign_in', 'app') },
    {
      name: 'signature',
      label: 'Shared access signature',
      hint: 'The text that starts with “sv=” or “sp=”. It stays in the secret store of this computer.',
      type: 'secret',
      when: is('sign_in', 'signature'),
      wrong: (value) =>
        value.includes('sig=')
          ? null
          : 'Enter the whole shared access signature. A part of it is “sig=”.',
    },
    {
      name: 'account_key',
      label: 'Access key',
      hint: 'Key 1 or key 2, not the connection string. It stays in the secret store of this computer.',
      type: 'secret',
      when: is('sign_in', 'key'),
      wrong: (value) => (value ? null : 'Enter the access key.'),
    },
    {
      name: 'container',
      label: 'Container',
      hint: 'You can leave it empty and choose from a list, if you may see all containers.',
      optional: true,
      wrong: (value) =>
        /^[a-z0-9$-]{0,63}$/.test(value)
          ? null
          : 'Enter only the name of the container. It has small letters, digits and hyphens.',
    },
    {
      name: 'prefix',
      label: 'Start of the names',
      hint: 'Reads only a part of the container. For a folder, end with a slash, for example contracts/2026/.',
      optional: true,
    },
  ],
  addresses: (values) => [
    blobHost(values['account'] ?? '') ?? 'your storage account',
    ...(byMicrosoft(values) ? ['login.microsoftonline.com'] : []),
  ],
};

export const REMOTE_KINDS: readonly RemoteKind[] = [
  sharepoint,
  googleDrive,
  confluence,
  s3,
  azureBlob,
  googleStorage,
  fileShare,
];

/** What a person can connect. A file share waits for the network guard, which does not know this
 * kind of address yet (comment on #20). Take the filter out when it does. */
export const OFFERED_KINDS = REMOTE_KINDS.filter((known) => known !== fileShare);

export function remoteKind(kind: string): RemoteKind | undefined {
  return REMOTE_KINDS.find((known) => known.kind === kind);
}

/** The place that a source reads, for people. `null` when none is chosen yet. */
export function placeOf(source: Source): string | null {
  const { place, bucket, container, prefix, address, folder } = source.settings;
  if (source.kind === fileShare.kind) return folder ? `${address}, ${folder}` : String(address);
  const inStore = bucket || container;
  if (inStore) return prefix ? `${inStore}, ${prefix}` : String(inStore);
  return place ? String(place) : null;
}

/** Whose account a person signs in with for this source. `null` when nobody has to. */
export function accountOf(source: Source): string | null {
  if (source.settings['sign_in'] !== 'user') return null;
  return remoteKind(source.kind)?.account ?? null;
}

/** The fields that are on the screen now. */
export function shownFields(kind: RemoteKind, values: Values): RemoteField[] {
  return kind.fields.filter((known) => known.when?.(values) ?? true);
}

/** What the form shows first. A secret never comes back from the engine. */
export function firstValues(kind: RemoteKind, source?: Source): Record<string, string> {
  return Object.fromEntries(
    kind.fields.map((field) => {
      const saved = field.type === 'secret' ? undefined : source?.settings[field.name];
      return [field.name, saved == null ? (field.options?.[0]?.value ?? '') : String(saved)];
    }),
  );
}

/** The fields that are on the screen now, split into settings and secrets. */
export function toSave(kind: RemoteKind, values: Values) {
  const shown = shownFields(kind, values);
  const pick = (secret: boolean) =>
    Object.fromEntries(
      shown
        .filter((field) => (field.type === 'secret') === secret)
        .map((field) => [field.name, values[field.name]?.trim() ?? ''] as const)
        .filter(([, value]) => value !== '' || !secret),
    );
  return { settings: pick(false), secrets: pick(true) };
}
