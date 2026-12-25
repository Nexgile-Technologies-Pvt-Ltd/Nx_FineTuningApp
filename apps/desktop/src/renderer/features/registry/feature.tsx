import { defineFeature } from '../../app/feature';
import { ExportScreen } from './ExportScreen';
import { GateScreen } from './GateScreen';
import { GatesScreen } from './GatesScreen';
import { ImportScreen } from './ImportScreen';
import { KeysScreen } from './KeysScreen';
import { TraceScreen } from './TraceScreen';
import { VersionScreen } from './VersionScreen';
import { VersionsScreen } from './VersionsScreen';

export default defineFeature({
  module: 'registry',
  menu: [
    { label: 'Model versions', icon: 'archive', path: '/registry', group: 'models', order: 60 },
    { label: 'Decisions', icon: 'check', path: '/registry/gates', group: 'models', order: 65 },
  ],
  routes: [
    { path: '/registry', title: 'Model versions', screen: VersionsScreen },
    { path: '/registry/versions/:id', title: 'Model version', screen: VersionScreen },
    { path: '/registry/versions/:id/export', title: 'Export a version', screen: ExportScreen },
    { path: '/registry/import', title: 'Import a version', screen: ImportScreen },
    { path: '/registry/trace', title: 'Trace', screen: TraceScreen },
    { path: '/registry/gates', title: 'Decisions', screen: GatesScreen },
    { path: '/registry/gates/:id', title: 'Decision', screen: GateScreen },
    { path: '/registry/keys', title: 'Signing keys', screen: KeysScreen },
  ],
});
