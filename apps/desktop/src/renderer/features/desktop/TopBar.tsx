/** The right end of the top bar: where the user works, and whether there is a connection. */
import { unwrap } from '@nexgile/api-client';
import { useRequest } from '@nexgile/ui';
import { BackupNews } from './backup/BackupNews';
import { ConnectionButton } from './connection/ConnectionPanel';
import { engine } from './here';
import { WhileAway } from './jobs/WhileAway';
import { Place } from './servers/Place';
import { SignInDialog } from './servers/SignInDialog';
import { currentOf, useServers } from './servers/servers';
import { VersionNews } from './updates/VersionNews';

export function TopBar() {
  const status = useRequest((signal) => unwrap(engine.GET('/api/v1/core/status', { signal })), []);
  const data = status.status === 'ready' ? status.data : null;
  const hasSecurity =
    data?.modules.some((one) => one.name === 'security' && one.source === 'real') ?? false;
  const isHere = currentOf(useServers()) === null;
  return (
    <div className="desktop-top nx-row">
      <Place workspace={data?.workspace?.name ?? null} />
      <ConnectionButton hasSecurity={hasSecurity} />
      <BackupNews />
      <VersionNews />
      {/* It leads to jobs of this computer. */}
      {isHere && <WhileAway />}
      <SignInDialog />
    </div>
  );
}
