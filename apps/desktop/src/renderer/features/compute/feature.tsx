import { defineFeature } from '../../app/feature';
import { ComputeScreen } from './ComputeScreen';
import { GpuServerScreen } from './GpuServerScreen';

/** What this computer can do, and the software for it. */
export default defineFeature({
  module: 'compute',
  menu: [{ label: 'Compute', icon: 'settings', path: '/compute', group: 'system', order: 10 }],
  routes: [
    { path: '/compute', title: 'Compute', screen: ComputeScreen },
    { path: '/compute/servers/:serverId', title: 'GPU server', screen: GpuServerScreen },
  ],
});
