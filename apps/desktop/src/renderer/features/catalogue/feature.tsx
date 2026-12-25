import { defineFeature } from '../../app/feature';
import { CatalogueScreen } from './CatalogueScreen';
import { ChangesScreen } from './ChangesScreen';
import { ConnectionsScreen } from './ConnectionsScreen';
import { ImportScreen } from './ImportScreen';
import { ModelScreen } from './ModelScreen';
import { RulesScreen } from './RulesScreen';

export default defineFeature({
  module: 'catalogue',
  menu: [
    {
      label: 'Model catalogue',
      icon: 'table',
      path: '/catalogue',
      group: 'models',
      order: 10,
    },
  ],
  routes: [
    { path: '/catalogue', title: 'Model catalogue', screen: CatalogueScreen },
    {
      path: '/catalogue/rules',
      title: 'Rules for models',
      screen: RulesScreen,
    },
    {
      path: '/catalogue/changes',
      title: 'Changes to licences and terms',
      screen: ChangesScreen,
    },
    {
      path: '/catalogue/connections',
      title: 'Connections to model services',
      screen: ConnectionsScreen,
    },
    {
      path: '/catalogue/import',
      title: 'Import a model',
      screen: ImportScreen,
    },
    { path: '/catalogue/models/:id', title: 'Model', screen: ModelScreen },
  ],
});
