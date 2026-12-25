import { defineFeature } from '../../app/feature';
import { ComparisonScreen } from './ComparisonScreen';
import { DocumentScreen } from './DocumentScreen';
import { DocumentsScreen } from './DocumentsScreen';
import { HeldScreen } from './HeldScreen';
import { NarrowedScreen } from './NarrowedScreen';
import { PlaceScreen } from './PlaceScreen';
import { ReadersScreen } from './ReadersScreen';
import { ReviewScreen } from './ReviewScreen';
import { ScopeScreen } from './ScopeScreen';
import { SourceScreen } from './SourceScreen';
import { SourcesScreen } from './SourcesScreen';

export default defineFeature({
  module: 'sources',
  menu: [
    { label: 'Sources', icon: 'folder', path: '/sources', group: 'data', order: 10 },
    { label: 'Documents', icon: 'document', path: '/sources/documents', group: 'data', order: 11 },
    {
      label: 'Documents to check',
      icon: 'edit',
      path: '/sources/review',
      group: 'data',
      order: 12,
    },
    { label: 'Held back', icon: 'statePaused', path: '/sources/held', group: 'data', order: 13 },
  ],
  routes: [
    { path: '/sources', title: 'Sources', screen: SourcesScreen },
    { path: '/sources/documents', title: 'Documents', screen: DocumentsScreen },
    { path: '/sources/review', title: 'Documents to check', screen: ReviewScreen },
    { path: '/sources/held', title: 'Held back', screen: HeldScreen },
    { path: '/sources/access', title: 'Fewer people may see them', screen: NarrowedScreen },
    { path: '/sources/readers', title: 'Readers', screen: ReadersScreen },
    {
      path: '/sources/comparisons/:comparisonId',
      title: 'Two readers compared',
      screen: ComparisonScreen,
    },
    { path: '/sources/documents/:documentId', title: 'Document', screen: DocumentScreen },
    { path: '/sources/connections/:sourceId', title: 'Source', screen: SourceScreen },
    { path: '/sources/connections/:sourceId/place', title: 'Place', screen: PlaceScreen },
    { path: '/sources/connections/:sourceId/scope', title: 'Files', screen: ScopeScreen },
  ],
});
