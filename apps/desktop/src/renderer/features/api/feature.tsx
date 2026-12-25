import { defineFeature } from '../../app/feature';
import { AccessScreen } from './AccessScreen';
import { FileScreen, GuideScreen } from './GuideScreen';
import { ReferenceScreen } from './ReferenceScreen';
import { RouteScreen } from './RouteScreen';

export default defineFeature({
  module: 'api',
  menu: [{ label: 'API', icon: 'computer', path: '/api', group: 'system', order: 30 }],
  routes: [
    { path: '/api', title: 'API for scripts', screen: AccessScreen },
    { path: '/api/guide', title: 'Guide to the API', screen: GuideScreen },
    { path: '/api/guide/:file', title: 'File of the guide', screen: FileScreen },
    { path: '/api/reference', title: 'Reference of the API', screen: ReferenceScreen },
    { path: '/api/reference/:route', title: 'Route of the API', screen: RouteScreen },
  ],
});
