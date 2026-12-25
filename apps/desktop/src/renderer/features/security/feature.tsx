import { defineFeature } from '../../app/feature';
import { ActivityScreen } from './ActivityScreen';
import { ConnectionsScreen } from './ConnectionsScreen';
import { LicencesCard } from './Licences';
import { SecretsScreen } from './SecretsScreen';
import { WorkspaceLockedScreen } from './WorkspaceKey';

export default defineFeature({
  module: 'security',
  menu: [{ label: 'Security', icon: 'check', path: '/security', group: 'system', order: 20 }],
  routes: [
    { path: '/security', title: 'Activity log', screen: ActivityScreen },
    { path: '/security/connections', title: 'Outgoing connections', screen: ConnectionsScreen },
    { path: '/security/secrets', title: 'Passwords and keys', screen: SecretsScreen },
  ],
  about: LicencesCard,
  problemScreens: { 'security.workspace_locked': WorkspaceLockedScreen },
});
