import { defineFeature } from '../../app/feature';
import { RunScreen } from './RunScreen';
import { RunsScreen } from './RunsScreen';
import { StartScreen } from './StartScreen';

/** Let a large model write answers, and train a small one on them. */
export default defineFeature({
  module: 'distill',
  menu: [{ label: 'Distillation', icon: 'copy', path: '/distill', group: 'models', order: 35 }],
  routes: [
    { path: '/distill', title: 'Distillation', screen: RunsScreen },
    { path: '/distill/new', title: 'New distillation', screen: StartScreen },
    { path: '/distill/runs/:id', title: 'Distillation', screen: RunScreen },
  ],
});
