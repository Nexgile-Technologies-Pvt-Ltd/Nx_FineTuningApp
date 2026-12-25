import { defineFeature } from '../../app/feature';
import { HelloScreen } from './HelloScreen';

/** The example module. The app finds this file by itself. */
export default defineFeature({
  module: 'hello',
  menu: [{ label: 'Hello', icon: 'stateInfo', path: '/hello', group: 'system', order: 90 }],
  routes: [{ path: '/hello', title: 'Hello', screen: HelloScreen }],
});
