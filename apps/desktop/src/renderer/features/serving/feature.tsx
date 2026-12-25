import { defineFeature } from '../../app/feature';
import { ServersScreen } from './ServersScreen';

/** The models that answer on this computer. */
export default defineFeature({
  module: 'serving',
  menu: [{ label: 'Model servers', icon: 'play', path: '/serving', group: 'live', order: 40 }],
  routes: [{ path: '/serving', title: 'Model servers', screen: ServersScreen }],
});
