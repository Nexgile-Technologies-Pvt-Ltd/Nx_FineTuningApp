import { defineFeature } from '../../app/feature';
import { KeysScreen } from './KeysScreen';
import { VersionScreen } from './VersionScreen';
import { VersionsScreen } from './VersionsScreen';

export default defineFeature({
  module: 'registry',
  menu: [
    { label: 'Model versions', icon: 'archive', path: '/registry', group: 'models', order: 60 },
  ],
  routes: [
    { path: '/registry', title: 'Model versions', screen: VersionsScreen },
    { path: '/registry/versions/:id', title: 'Model version', screen: VersionScreen },
    { path: '/registry/keys', title: 'Signing keys', screen: KeysScreen },
  ],
});
