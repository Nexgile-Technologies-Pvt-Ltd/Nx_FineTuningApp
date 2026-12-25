import { defineFeature } from '../../app/feature';
import { AccessScreen } from './AccessScreen';
import { AgentsScreen } from './AgentsScreen';
import { CopiesScreen } from './CopiesScreen';
import { FileScreen, GuideScreen } from './GuideScreen';
import { ReferenceScreen } from './ReferenceScreen';
import { RouteScreen } from './RouteScreen';
import { TuningScreen } from './TuningScreen';

export default defineFeature({
  module: 'api',
  menu: [
    { label: 'API', icon: 'computer', path: '/api', group: 'system', order: 30 },
    { label: 'Copies of runs', icon: 'upload', path: '/api/runs', group: 'models', order: 70 },
  ],
  routes: [
    { path: '/api', title: 'API for scripts', screen: AccessScreen },
    { path: '/api/agents', title: 'What agents ask', screen: AgentsScreen },
    { path: '/api/tuning', title: 'Tuning jobs of scripts', screen: TuningScreen },
    { path: '/api/runs', title: 'Copies of runs', screen: CopiesScreen },
    { path: '/api/guide', title: 'Guide to the API', screen: GuideScreen },
    { path: '/api/guide/:file', title: 'File of the guide', screen: FileScreen },
    { path: '/api/reference', title: 'Reference of the API', screen: ReferenceScreen },
    { path: '/api/reference/:route', title: 'Route of the API', screen: RouteScreen },
  ],
});
