import { defineFeature } from '../../app/feature';
import { ActivityScreen } from './ActivityScreen';
import { ConnectionsScreen } from './ConnectionsScreen';
import { ConsoleScreen } from './ConsoleScreen';
import { LicencesCard } from './Licences';
import { PeopleScreen } from './PeopleScreen';
import { SecretsScreen } from './SecretsScreen';
import { SignInScreen } from './SignInScreen';
import { WorkspaceLockedScreen } from './WorkspaceKey';

export default defineFeature({
  module: 'security',
  menu: [{ label: 'Security', icon: 'check', path: '/security', group: 'system', order: 20 }],
  routes: [
    { path: '/security', title: 'Activity log', screen: ActivityScreen },
    { path: '/security/connections', title: 'Outgoing connections', screen: ConnectionsScreen },
    { path: '/security/secrets', title: 'Passwords and keys', screen: SecretsScreen },
    { path: '/security/console', title: 'Health', screen: ConsoleScreen },
    { path: '/security/sign-in', title: 'Sign-in', screen: SignInScreen },
    { path: '/security/people', title: 'People and roles', screen: PeopleScreen },
  ],
  about: LicencesCard,
  problemScreens: { 'security.workspace_locked': WorkspaceLockedScreen },
});
