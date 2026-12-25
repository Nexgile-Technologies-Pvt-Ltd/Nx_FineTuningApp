import { defineFeature } from '../../app/feature';
import { ToolsScreen } from './agents';
import { ForkScreen } from './ForkScreen';
import { GradersScreen } from './graders';
import { LaunchPage } from './LaunchPage';
import { LaunchScreen } from './LaunchScreen';
import { RunScreen } from './RunScreen';
import { ScriptsScreen } from './ScriptsScreen';
import { SearchForm } from './SearchForm';
import { SearchPage } from './SearchPage';
import { TrainingScreen } from './TrainingScreen';

/** Train up to five base models on the same data, and watch them. */
export default defineFeature({
  module: 'training',
  menu: [{ label: 'Training', icon: 'chart', path: '/training', group: 'models', order: 30 }],
  routes: [
    { path: '/training', title: 'Training', screen: TrainingScreen },
    { path: '/training/new', title: 'New training', screen: LaunchScreen },
    { path: '/training/searches/new', title: 'Search for good settings', screen: SearchForm },
    { path: '/training/searches/:id', title: 'Search', screen: SearchPage },
    { path: '/training/launches/:id', title: 'Candidates', screen: LaunchPage },
    { path: '/training/runs/:id', title: 'Training run', screen: RunScreen },
    { path: '/training/runs/:id/fork', title: 'Fork a run', screen: ForkScreen },
    { path: '/training/scripts', title: 'Custom training scripts', screen: ScriptsScreen },
    { path: '/training/graders', title: 'Test the graders', screen: GradersScreen },
    { path: '/training/tools', title: 'Simulated tools', screen: ToolsScreen },
  ],
});
