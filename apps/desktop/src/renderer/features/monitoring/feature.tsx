import { defineFeature } from '../../app/feature';
import { AlertBell } from './AlertBell';
import { CasesScreen } from './CasesScreen';
import { CheckScreen } from './CheckScreen';
import { LineScreen } from './LineScreen';
import { MonitoringScreen } from './MonitoringScreen';
import { RefreshScreen } from './RefreshScreen';
import { RemovalScreen } from './RemovalScreen';
import { RemovalsScreen } from './RemovalsScreen';
import { TrafficScreen } from './TrafficScreen';
import './monitoring.css';

export default defineFeature({
  module: 'monitoring',
  menu: [{ label: 'Live checks', icon: 'check', path: '/monitoring', group: 'live', order: 70 }],
  routes: [
    { path: '/monitoring', title: 'Live checks', screen: MonitoringScreen },
    { path: '/monitoring/lines/:id', title: 'Checks of a model line', screen: LineScreen },
    { path: '/monitoring/lines/:id/traffic', title: 'Live traffic', screen: TrafficScreen },
    {
      path: '/monitoring/lines/:id/refresh',
      title: 'Refresh of a model line',
      screen: RefreshScreen,
    },
    {
      path: '/monitoring/lines/:id/test-cases',
      title: 'Test cases and changed documents',
      screen: CasesScreen,
    },
    { path: '/monitoring/checks/:id', title: 'Check', screen: CheckScreen },
    { path: '/monitoring/removals', title: 'Removals', screen: RemovalsScreen },
    { path: '/monitoring/removals/:id', title: 'Removal', screen: RemovalScreen },
  ],
  topBar: AlertBell,
});
