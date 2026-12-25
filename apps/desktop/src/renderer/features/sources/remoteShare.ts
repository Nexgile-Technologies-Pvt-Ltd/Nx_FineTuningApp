import type { RemoteKind } from './remoteFields';

const HOST = /^([a-z0-9._-]+|\[[0-9a-f:.]+\])(?::([0-9]{1,5}))?$/i;
const USUAL_PORT = '445';

/** The computer and the share in `\\files\claims\2026` or `smb://files:4450/claims`. */
function parts(address: string): { host: string; port: string } | null {
  const typed = address.trim();
  const isLink = /^smb:\/\//i.test(typed);
  if (!isLink && !/^[\\/]{2}/.test(typed)) return null;
  const [computer = '', share = ''] = isLink
    ? typed.slice('smb://'.length).split('/')
    : typed.replaceAll('\\', '/').replace(/^\/+/, '').split('/');
  const found = HOST.exec(computer);
  if (!found?.[1] || !share) return null;
  const host = found[1].replace(/^\[|\]$/g, '').toLowerCase();
  return { host, port: String(Number(found[2] ?? USUAL_PORT)) };
}

export const fileShare: RemoteKind = {
  kind: 'smb',
  label: 'a file share that is not connected on this computer',
  intro:
    'When the share is a drive or a folder on this computer already, connect it as a folder on this computer. That is simpler, and the app needs no password.',
  fields: [
    {
      name: 'at',
      label: 'Where is the file server?',
      hint: '',
      type: 'choice',
      options: [
        { value: 'inside', label: 'In our own network', hint: '' },
        {
          value: 'internet',
          label: 'On the internet',
          hint: 'For example Azure Files. The app then only connects with encryption.',
        },
      ],
    },
    {
      name: 'address',
      label: 'Address of the share',
      hint: 'For example \\\\files\\claims, or smb://files.company.example/claims.',
      wrong: (value) =>
        parts(value) ? null : 'Enter the server and the share, for example \\\\files\\claims.',
    },
    {
      name: 'folder',
      label: 'Folder in the share',
      hint: 'You can leave it empty and choose it later. For example contracts\\2026.',
      optional: true,
      wrong: (value) =>
        value.split(/[\\/]/).some((part) => part === '.' || part === '..')
          ? 'Enter a folder without “.” and “..”.'
          : null,
    },
    {
      name: 'user',
      label: 'User',
      hint: 'For example COMPANY\\name, or name@company.example. Best is a user that may only read.',
      wrong: (value) =>
        /^[^/:*?"<>|]+$/.test(value) ? null : 'Enter the user, for example COMPANY\\name.',
    },
    {
      name: 'password',
      label: 'Password',
      hint: 'It stays in the secret store of this computer.',
      type: 'secret',
      wrong: (value) => (value ? null : 'Enter the password.'),
    },
  ],
  addresses: ({ address = '' }) => {
    const found = parts(address);
    return [found ? `${found.host}:${found.port}` : 'your file server'];
  },
};
