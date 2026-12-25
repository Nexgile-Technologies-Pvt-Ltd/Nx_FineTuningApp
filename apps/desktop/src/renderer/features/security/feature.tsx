import { defineFeature } from '../../app/feature';
import { ActivityScreen } from './ActivityScreen';
import { ConnectionsScreen } from './ConnectionsScreen';
import { ConsoleScreen } from './ConsoleScreen';
import { EmergencyScreen } from './EmergencyScreen';
import { LicencesCard } from './Licences';
import { LogExportScreen } from './LogExportScreen';
import { PeopleScreen } from './PeopleScreen';
import { ProtectionScreen } from './ProtectionScreen';
import { SecretsScreen } from './SecretsScreen';
import { ServiceAccountsScreen } from './ServiceAccountsScreen';
import { SignInScreen, SignInSettings } from './SignInScreen';
import { TimeLimitsScreen } from './TimeLimitsScreen';
import { WorkspaceLockedScreen } from './WorkspaceKey';

export default defineFeature({
  module: 'security',
  menu: [{ label: 'Security', icon: 'check', path: '/security', group: 'system', order: 20 }],
  routes: [
    { path: '/security', title: 'Activity log', screen: ActivityScreen },
    { path: '/security/connections', title: 'Outgoing connections', screen: ConnectionsScreen },
    { path: '/security/secrets', title: 'Passwords and keys', screen: SecretsScreen },
    { path: '/security/protection', title: 'Keys and regions', screen: ProtectionScreen },
    { path: '/security/log-export', title: 'Log export', screen: LogExportScreen },
    { path: '/security/time-limits', title: 'Time limits', screen: TimeLimitsScreen },
    { path: '/security/console', title: 'Health', screen: ConsoleScreen },
    { path: '/security/sign-in', title: 'Sign-in', screen: SignInScreen },
    { path: '/security/people', title: 'People and roles', screen: PeopleScreen },
    {
      path: '/security/service-accounts',
      title: 'Service accounts',
      screen: ServiceAccountsScreen,
    },
    { path: '/security/emergency', title: 'Emergency access', screen: EmergencyScreen },
  ],
  about: LicencesCard,
  problemScreens: {
    'security.workspace_locked': WorkspaceLockedScreen,
    // The team server has no login service yet. The part “desktop” shows this inside its own page (#44).
    'security.sign_in_setup': SignInSettings,
  },
});
