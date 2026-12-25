import { defineFeature } from '../../app/feature';
import { GradersScreen } from './GradersScreen';
import { JudgeScreen } from './JudgeScreen';
import { LabelScreen } from './LabelScreen';
import { LeakSettingsScreen } from './LeakSettingsScreen';
import { OwnGradersScreen } from './OwnGradersScreen';
import { ReleaseCheckScreen } from './ReleaseCheckScreen';
import { ReleaseRulesScreen } from './ReleaseRulesScreen';
import { RunCaseScreen } from './RunCaseScreen';
import { RunScreen } from './RunScreen';
import { RunsScreen } from './RunsScreen';
import { TestSetScreen } from './TestSetScreen';
import { TestSetsScreen } from './TestSetsScreen';

export default defineFeature({
  module: 'evaluation',
  menu: [{ label: 'Evaluation', icon: 'chart', path: '/evaluation', group: 'models', order: 40 }],
  routes: [
    { path: '/evaluation', title: 'Test sets', screen: TestSetsScreen },
    { path: '/evaluation/graders', title: 'Try a grader', screen: GradersScreen },
    { path: '/evaluation/test-sets/:id', title: 'Test set', screen: TestSetScreen },
    { path: '/evaluation/test-sets/:id/judges/:graderId', title: 'Judge', screen: JudgeScreen },
    { path: '/evaluation/test-sets/:id/label/:graderId', title: 'Labels', screen: LabelScreen },
    { path: '/evaluation/runs', title: 'Runs', screen: RunsScreen },
    { path: '/evaluation/runs/:id', title: 'Run', screen: RunScreen },
    { path: '/evaluation/runs/:id/cases/:caseId', title: 'Answers', screen: RunCaseScreen },
    { path: '/evaluation/versions/:id', title: 'Release check', screen: ReleaseCheckScreen },
    { path: '/evaluation/lines/:lineId/rules', title: 'Release rules', screen: ReleaseRulesScreen },
    { path: '/evaluation/lines/:lineId/graders', title: 'Own graders', screen: OwnGradersScreen },
    { path: '/evaluation/lines/:lineId/leaks', title: 'Leak tests', screen: LeakSettingsScreen },
  ],
});
