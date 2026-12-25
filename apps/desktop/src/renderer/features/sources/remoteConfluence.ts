import { both, is, type RemoteKind, type Values } from './remoteFields';

const CLOUD_HOST = /\.(atlassian\.net|jira\.com)$/;

/** The address of a Confluence. In the cloud, `https://` can be missing. */
function site(text: string): URL | null {
  const typed = text.trim();
  const address = typed.includes('://') ? typed : `https://${typed}`;
  if (!typed || !/^https?:/i.test(address) || !URL.canParse(address)) return null;
  const url = new URL(address);
  return url.username || url.password || url.search || url.hash ? null : url;
}

const isCloudSite = (url: URL | null) =>
  url?.protocol === 'https:' && CLOUD_HOST.test(url.hostname);

const inCloud = is('at', 'cloud');
const onOwnServer = is('at', 'inside', 'internet');

export const confluence: RemoteKind = {
  kind: 'confluence',
  label: 'Confluence',
  tellsAccess: true,
  intro:
    'The app reads the pages and their attachments with a token. It sees what the user of the token may see. The guide below says how to make one that can only read.',
  fields: [
    {
      name: 'at',
      label: 'Where is your Confluence?',
      hint: '',
      type: 'choice',
      options: [
        {
          value: 'cloud',
          label: 'In the cloud of Atlassian',
          hint: 'Its address ends with .atlassian.net.',
        },
        {
          value: 'inside',
          label: 'On a server in our own network',
          hint: 'It needs Confluence 7.18 or newer.',
        },
        {
          value: 'internet',
          label: 'On our own server that can be reached from the internet',
          hint: 'It needs Confluence 7.18 or newer.',
        },
      ],
    },
    {
      name: 'address',
      label: 'Address',
      hint: 'For example https://your-company.atlassian.net.',
      when: inCloud,
      wrong: (value) =>
        isCloudSite(site(value))
          ? null
          : 'Enter the address of your site, for example https://your-company.atlassian.net.',
    },
    {
      name: 'address',
      label: 'Address',
      hint: 'As in the browser on the first page, for example https://wiki.company.example/confluence.',
      when: onOwnServer,
      wrong: (value) => {
        const url = site(value);
        if (isCloudSite(url))
          return 'This address is in the cloud of Atlassian. Choose that above.';
        return url
          ? null
          : 'Enter the address, for example https://wiki.company.example/confluence.';
      },
    },
    {
      name: 'email',
      label: 'Email address',
      hint: 'Of the user or the service account that the token belongs to.',
      when: inCloud,
      wrong: (value) =>
        /^[^\s:@]+@[^\s:@]+$/.test(value) ? null : 'Enter the email address of the token’s user.',
    },
    {
      name: 'token',
      label: 'API token',
      hint: 'It stays in the secret store of this computer.',
      type: 'secret',
      when: inCloud,
      wrong: (value) => (value ? null : 'Enter the API token.'),
    },
    {
      name: 'token',
      label: 'Personal access token',
      hint: 'It stays in the secret store of this computer.',
      type: 'secret',
      when: onOwnServer,
      wrong: (value) => (value ? null : 'Enter the personal access token.'),
    },
    {
      name: 'token_has_scopes',
      label: 'What may this token do?',
      hint: '',
      type: 'choice',
      when: inCloud,
      options: [
        {
          value: 'true',
          label: 'Only what was chosen for it (a token with scopes)',
          hint: 'It can be limited to reading. The guide names the scopes.',
        },
        {
          value: 'false',
          label: 'Everything that its user may do (a token without scopes)',
          hint: 'Better make one with scopes.',
        },
      ],
    },
  ],
  addresses: (values: Values) => {
    const url = site(values['address'] ?? '');
    if (onOwnServer(values)) return [url ? withPort(url) : 'your Confluence'];
    return [
      url && isCloudSite(url) ? url.hostname : 'your Confluence',
      ...(both(inCloud, is('token_has_scopes', 'true'))(values) ? ['api.atlassian.com'] : []),
      'api.media.atlassian.com',
    ];
  },
};

/** As the engine names it: with the port, when it is not the usual one of https. */
function withPort(url: URL): string {
  return url.protocol === 'http:' && !url.port ? `${url.host}:80` : url.host;
}
