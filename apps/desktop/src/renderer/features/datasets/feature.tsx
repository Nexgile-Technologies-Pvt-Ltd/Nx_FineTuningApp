import { defineFeature } from '../../app/feature';
import { CompareScreen } from './CompareScreen';
import { DatasetsScreen } from './DatasetsScreen';
import { VersionScreen } from './VersionScreen';

export default defineFeature({
  module: 'datasets',
  menu: [{ label: 'Datasets', icon: 'table', path: '/datasets', group: 'data', order: 40 }],
  routes: [
    { path: '/datasets', title: 'Datasets', screen: DatasetsScreen },
    { path: '/datasets/compare', title: 'Compare dataset versions', screen: CompareScreen },
    { path: '/datasets/versions/:id', title: 'Dataset version', screen: VersionScreen },
  ],
});
