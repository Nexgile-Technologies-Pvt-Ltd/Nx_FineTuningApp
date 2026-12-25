/** The right end of the top bar: which workspace is open, and whether there is a connection. */
import { unwrap } from '@nexgile/api-client';
import { Icon, useRequest } from '@nexgile/ui';
import { engine } from '../../app/engine';
import { BackupNews } from './backup/BackupNews';
import { ConnectionButton } from './connection/ConnectionPanel';
import { WhileAway } from './jobs/WhileAway';
import { VersionNews } from './updates/VersionNews';

export function TopBar() {
  const status = useRequest((signal) => unwrap(engine.GET('/api/v1/core/status', { signal })), []);
  const data = status.status === 'ready' ? status.data : null;
  const hasSecurity =
    data?.modules.some((one) => one.name === 'security' && one.source === 'real') ?? false;
  return (
    <div className="desktop-top nx-row">
      {data?.workspace && (
        <a href="#/desktop/workspaces" className="desktop-workspace">
          <Icon name="folder" />
          <span className="nx-sr">Workspace: </span>
          <span dir="auto">{data.workspace.name}</span>
        </a>
      )}
      <ConnectionButton hasSecurity={hasSecurity} />
      <BackupNews />
      <VersionNews />
      <WhileAway />
    </div>
  );
}
