import { defineFeature } from '../../app/feature';
import { ForkScreen } from './ForkScreen';
import { LaunchPage } from './LaunchPage';
import { LaunchScreen } from './LaunchScreen';
import { RunScreen } from './RunScreen';
import { TrainingScreen } from './TrainingScreen';

/** Train up to five base models on the same data, and watch them. */
export default defineFeature({
  module: 'training',
  menu: [{ label: 'Training', icon: 'chart', path: '/training', group: 'models', order: 30 }],
  routes: [
    { path: '/training', title: 'Training', screen: TrainingScreen },
    { path: '/training/new', title: 'New training', screen: LaunchScreen },
    { path: '/training/launches/:id', title: 'Candidates', screen: LaunchPage },
    { path: '/training/runs/:id', title: 'Training run', screen: RunScreen },
    { path: '/training/runs/:id/fork', title: 'Fork a run', screen: ForkScreen },
  ],
});
