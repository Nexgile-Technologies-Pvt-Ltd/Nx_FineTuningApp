import { defineFeature } from '../../app/feature';
import { AgentsScreen } from './AgentsScreen';
import { ModelsScreen } from './ModelsScreen';

export default defineFeature({
  module: 'router',
  menu: [{ label: 'Router', icon: 'arrowRight', path: '/router', group: 'live', order: 20 }],
  routes: [
    { path: '/router', title: 'Router: agents', screen: AgentsScreen },
    { path: '/router/models', title: 'Router: models', screen: ModelsScreen },
  ],
});
