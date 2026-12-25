import { defineFeature } from '../../app/feature';
import { GradersScreen } from './GradersScreen';
import { TestSetScreen } from './TestSetScreen';
import { TestSetsScreen } from './TestSetsScreen';

export default defineFeature({
  module: 'evaluation',
  menu: [{ label: 'Evaluation', icon: 'chart', path: '/evaluation', group: 'models', order: 40 }],
  routes: [
    { path: '/evaluation', title: 'Test sets', screen: TestSetsScreen },
    { path: '/evaluation/graders', title: 'Try a grader', screen: GradersScreen },
    { path: '/evaluation/test-sets/:id', title: 'Test set', screen: TestSetScreen },
  ],
});
