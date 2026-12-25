/** What each kind of source on another computer has to know, in the words of its form. */
import type { Schemas } from '@nexgile/api-client';

type Source = Schemas['SourceInfo'];
export type Values = Readonly<Record<string, string>>;

export interface RemoteField {
  name: string;
  label: string;
  hint: string;
  type?: 'text' | 'secret' | 'choice';
  options?: ReadonlyArray<{ value: string; label: string; hint: string }>;
  optional?: boolean;
  /** Without this, the field is always there. */
  when?: (values: Values) => boolean;
  wrong?: (value: string) => string | null;
}

export interface RemoteKind {
  kind: string;
  label: string;
  /** What the button and the dialog call it. */
  noun: string;
  intro: string;
  fields: readonly RemoteField[];
  /** The computers that the app has to reach, once the fields are filled in. */
  addresses: (values: Values) => string[];
}

const SHAREPOINT_SITE = /^(https:\/\/)?[a-z0-9-]+\.sharepoint\.com(\/|$)/i;
const CLIENT_ID = /^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

const sharepoint: RemoteKind = {
  kind: 'sharepoint',
  label: 'SharePoint',
  noun: 'SharePoint',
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

export const REMOTE_KINDS: readonly RemoteKind[] = [sharepoint];

export function remoteKind(kind: string): RemoteKind | undefined {
  return REMOTE_KINDS.find((known) => known.kind === kind);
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
  const shown = kind.fields.filter((field) => field.when?.(values) ?? true);
  const pick = (secret: boolean) =>
    Object.fromEntries(
      shown
        .filter((field) => (field.type === 'secret') === secret)
        .map((field) => [field.name, values[field.name]?.trim() ?? ''] as const)
        .filter(([, value]) => value !== '' || !secret),
    );
  return { settings: pick(false), secrets: pick(true) };
}
