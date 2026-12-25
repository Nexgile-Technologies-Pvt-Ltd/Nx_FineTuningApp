import { defineFeature } from '../../app/feature';
import { BackupCard } from './backup/BackupCard';
import './desktop.css';
import { DiagnosticsCard } from './diagnostics/DiagnosticsCard';
import { BackgroundCard } from './jobs/BackgroundCard';
import { OrganisationCard, OrganisationNews } from './organisation/Organisation';
import { ServerNews } from './servers/Place';
import { AppTooOld, ServerAway, ServerSetup, SignedOut } from './servers/ServerProblem';
import { TopBar } from './TopBar';
import { UpdatesCard } from './updates/UpdatesCard';
import { MissingWorkspace, NoWorkspace, UnsafeWorkspace } from './workspaces/NoWorkspace';
import { WorkspacesScreen } from './workspaces/WorkspacesScreen';

const Settings = () => (
  <>
    <OrganisationCard />
    <BackupCard />
    <UpdatesCard />
    <BackgroundCard />
    <DiagnosticsCard />
  </>
);

const News = () => (
  <>
    <OrganisationNews />
    <ServerNews />
  </>
);

/** The app itself: workspaces, team servers, the connection, updates, and work without a window. */
export default defineFeature({
  module: 'desktop',
  menu: [
    {
      label: 'Workspaces',
      icon: 'folder',
      path: '/desktop/workspaces',
      group: 'system',
      order: 80,
    },
  ],
  routes: [{ path: '/desktop/workspaces', title: 'Workspaces', screen: WorkspacesScreen }],
  topBar: TopBar,
  aboveScreens: News,
  about: Settings,
  problemScreens: {
    'core.no_workspace': NoWorkspace,
    'core.workspace_not_found': MissingWorkspace,
    'core.unsafe_folder': UnsafeWorkspace,
    // See `main/servers/screens.ts`.
    'desktop.server_signed_out': SignedOut,
    'desktop.server_away': ServerAway,
    'desktop.server_setup': ServerSetup,
    'desktop.app_too_old': AppTooOld,
  },
});
