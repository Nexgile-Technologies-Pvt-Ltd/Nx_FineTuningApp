/** Asks before the app returns to the version before, and says what would be lost. */
import { unwrap } from '@nexgile/api-client';
import { ConfirmDialog, formatDateTime, formatNumber, Load, plural, useRequest } from '@nexgile/ui';
import type { UpdateState } from '../../../../preload/contract';
import { engine } from '../../../app/engine';
import { isKnown, listWorkspaces } from '../workspaces/requests';

interface Loss {
  id: string;
  name: string;
  /** The copy from right before the update. */
  copyFrom: string;
  /** Entries of the activity log since then. Null for a workspace that is not open. */
  changes: number | null;
  /** Whether there are more than that. */
  more: boolean;
  /** The kinds of the newest changes, in words. */
  kinds: string[];
}

const LIMIT = 200;

async function whatIsLost(since: string, signal: AbortSignal): Promise<Loss[]> {
  const known = (await listWorkspaces(signal)).filter(isKnown);
  const losses = await Promise.all(
    known.map(async (workspace): Promise<Loss | null> => {
      const path = { workspace_id: workspace.id };
      const copies = await unwrap(
        engine.GET('/api/v1/core/workspaces/{workspace_id}/backups', { params: { path }, signal }),
      );
      const copy = copies.find(
        ({ reason, made_at }) => reason === 'upgrade' && Date.parse(made_at) >= Date.parse(since),
      );
      if (!copy) return null;
      const loss = { id: workspace.id, name: workspace.name, copyFrom: copy.made_at };
      if (!workspace.is_open) return { ...loss, changes: null, more: false, kinds: [] };
      const query = { since: copy.made_at, limit: LIMIT };
      const { items, next_cursor } = await unwrap(
        engine.GET('/api/v1/security/activity', { params: { query }, signal }),
      );
      const kinds = [...new Set(items.map(({ action }) => inWords(action)))].slice(0, 5);
      return { ...loss, changes: items.length, more: next_cursor !== null, kinds };
    }),
  );
  return losses.filter((loss) => loss !== null);
}

/** "datasets.version_frozen" becomes "version frozen". */
const inWords = (action: string): string =>
  action.slice(action.indexOf('.') + 1).replaceAll('_', ' ');

export function GoBack(props: {
  open: boolean;
  current: string;
  previous: NonNullable<UpdateState['previous']>;
  onConfirm: () => Promise<unknown>;
  onClose: () => void;
}) {
  const { open, current, previous, onConfirm, onClose } = props;
  return (
    <ConfirmDialog
      open={open}
      title={`Go back to version ${previous.version}?`}
      confirmLabel={`Go back to version ${previous.version}`}
      cancelLabel={`Stay at version ${current}`}
      danger
      onConfirm={async () => {
        await onConfirm();
      }}
      onClose={onClose}
    >
      <p>
        The app closes, installs version {previous.version}, and starts again. It then does not take
        version {current} again by itself.
      </p>
      {open && <Losses since={previous.updatedAt} />}
    </ConfirmDialog>
  );
}

function Losses({ since }: { since: string }) {
  const losses = useRequest((signal) => whatIsLost(since, signal), [since]);
  return (
    <Load
      state={losses}
      loadingLabel="Looking what would be lost"
      isEmpty={(list) => list.length === 0}
      whenEmpty={
        <p>Nothing is lost: the older version can read your workspaces as they are now.</p>
      }
    >
      {(list) => (
        <>
          <p>
            The older version cannot read these workspaces any more. They go back to the copy that
            the app made right before the update, and what changed since then is lost:
          </p>
          <ul>
            {list.map((loss) => (
              <li key={loss.id}>
                <strong dir="auto">{loss.name}</strong>: copy of {formatDateTime(loss.copyFrom)}.{' '}
                {changes(loss)}
              </li>
            ))}
          </ul>
          <p>
            The database as it is now stays in the folder “damaged” of the workspace, for support.
          </p>
        </>
      )}
    </Load>
  );
}

function changes({ changes: count, more, kinds }: Loss): string {
  if (count === null) return 'Open this workspace to see what changed.';
  if (count === 0) return 'Nothing was changed since then.';
  const number = more
    ? `More than ${formatNumber(count)} changes`
    : plural(count, 'change', 'changes');
  return `${number} since then, such as: ${kinds.join(', ')}.`;
}
