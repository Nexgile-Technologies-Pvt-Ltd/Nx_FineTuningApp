import { defineFeature } from '../../app/feature';
import { BackupCard } from './backup/BackupCard';
import './desktop.css';
import { DiagnosticsCard } from './diagnostics/DiagnosticsCard';
import { BackgroundCard } from './jobs/BackgroundCard';
import { TopBar } from './TopBar';
import { UpdatesCard } from './updates/UpdatesCard';
import { MissingWorkspace, NoWorkspace, UnsafeWorkspace } from './workspaces/NoWorkspace';
import { WorkspacesScreen } from './workspaces/WorkspacesScreen';

const Settings = () => (
  <>
    <BackupCard />
    <UpdatesCard />
    <BackgroundCard />
    <DiagnosticsCard />
  </>
);

/** The app itself: workspaces, the connection, updates, and work without a window. No module of the engine belongs to it. */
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
  about: Settings,
  problemScreens: {
    'core.no_workspace': NoWorkspace,
    'core.workspace_not_found': MissingWorkspace,
    'core.unsafe_folder': UnsafeWorkspace,
  },
});
