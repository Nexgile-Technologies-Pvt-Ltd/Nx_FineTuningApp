/** The app connects nowhere without permission, so the update address needs one as well. */
import { unwrap } from '@nexgile/api-client';
import { Button, ErrorState } from '@nexgile/ui';
import { engine } from '../../../app/engine';
import { useAction } from '../workspaces/useAction';

const NOT_ALLOWED = 'desktop.update_address_not_allowed';
const INTERNAL = 'desktop.update_address_internal';

export async function allowUpdates(address: string, internal: boolean): Promise<void> {
  const url = new URL(address);
  const body = {
    host: url.hostname,
    port: Number(url.port || 443),
    purpose: 'app_update' as const,
    internal,
    note: 'Updates of this app',
  };
  await unwrap(engine.POST('/api/v1/security/allowed-addresses', { body }));
}

export function AllowAddress(props: {
  /** The code of the problem that the app met. */
  code: string;
  address: string;
  onAllowed: () => Promise<unknown>;
}) {
  const { code, address, onAllowed } = props;
  const action = useAction();
  if (code !== NOT_ALLOWED && code !== INTERNAL) return null;
  return (
    <div className="nx-stack">
      <div>
        <Button
          busy={action.busy === 'allow'}
          onClick={() =>
            void action.run('allow', async () => {
              await allowUpdates(address, code === INTERNAL);
              await onAllowed();
            })
          }
        >
          {code === INTERNAL
            ? 'Allow this computer inside your network'
            : 'Allow this address for updates'}
        </Button>
      </div>
      {action.problem && <ErrorState problem={action.problem} compact />}
    </div>
  );
}
