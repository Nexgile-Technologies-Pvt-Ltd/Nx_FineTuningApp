import { formatBytes } from '@nexgile/ui';
import type { BackupModel } from '../../../../preload/contract';

/** Base models that are not in a backup. */
export function ModelList({ models }: { models: readonly BackupModel[] }) {
  return (
    <ul>
      {models.map(({ name, bytes, canLoadAgain }) => (
        <li key={name}>
          <span dir="auto">{name}</span> ({formatBytes(bytes)}).{' '}
          {canLoadAgain
            ? 'The app can load it again.'
            : 'It came from a folder, so keep that folder as well.'}
        </li>
      ))}
    </ul>
  );
}
