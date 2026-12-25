import { defineFeature } from '../../app/feature';
import { AgentsScreen } from './AgentsScreen';
import { AlertsScreen } from './AlertsScreen';
import { DraftScreen } from './DraftScreen';
import { HardCasesScreen } from './HardCasesScreen';
import { LogScreen } from './LogScreen';
import { ModelsScreen } from './ModelsScreen';
import { MovesScreen } from './MovesScreen';
import { PolicyScreen } from './PolicyScreen';
import { PricesScreen } from './PricesScreen';
import { RouterModelScreen } from './RouterModelScreen';
import { ShadowsScreen } from './ShadowsScreen';

export default defineFeature({
  module: 'router',
  menu: [{ label: 'Router', icon: 'arrowRight', path: '/router', group: 'live', order: 20 }],
  routes: [
    { path: '/router', title: 'Router: agents', screen: AgentsScreen },
    { path: '/router/models', title: 'Router: models', screen: ModelsScreen },
    { path: '/router/policy', title: 'Router: policy', screen: PolicyScreen },
    { path: '/router/policy/draft', title: 'Router: draft of the policy', screen: DraftScreen },
    { path: '/router/hard-cases', title: 'Router: hard cases', screen: HardCasesScreen },
    { path: '/router/alerts', title: 'Router: alerts', screen: AlertsScreen },
    { path: '/router/moves', title: 'Router: moves in steps', screen: MovesScreen },
    { path: '/router/shadow', title: 'Router: models in shadow', screen: ShadowsScreen },
    { path: '/router/router-model', title: 'Router: router model', screen: RouterModelScreen },
    { path: '/router/prices', title: 'Router: prices', screen: PricesScreen },
    { path: '/router/log', title: 'Router: decision log', screen: LogScreen },
  ],
});
