import { defineFeature } from '../../app/feature';
import { CheckScreen } from './categories/CheckScreen';
import { ListScreen } from './categories/ListScreen';
import { TemplatesScreen } from './copies/TemplatesScreen';
import { CurationScreen } from './CurationScreen';
import './curation.css';
import { DocumentScreen } from './privacy/DocumentScreen';
import { MarkScreen } from './privacy/MarkScreen';
import { OriginalsScreen } from './privacy/OriginalsScreen';
import { RulesScreen } from './privacy/RulesScreen';
import { SampleScreen } from './privacy/SampleScreen';

export default defineFeature({
  module: 'curation',
  menu: [{ label: 'Curation', icon: 'check', path: '/curation', group: 'data', order: 20 }],
  routes: [
    { path: '/curation', title: 'Curation', screen: CurationScreen },
    { path: '/curation/privacy/rules', title: 'Rules for personal data', screen: RulesScreen },
    { path: '/curation/privacy/sample', title: 'Sample check', screen: SampleScreen },
    { path: '/curation/privacy/sample/:id', title: 'Mark a sample', screen: MarkScreen },
    { path: '/curation/privacy/originals', title: 'Originals', screen: OriginalsScreen },
    { path: '/curation/privacy/documents/:id', title: 'Personal data', screen: DocumentScreen },
    { path: '/curation/categories', title: 'Categories and rules', screen: ListScreen },
    { path: '/curation/categories/check', title: 'How often is it right?', screen: CheckScreen },
    { path: '/curation/duplicates/templates', title: 'Template parts', screen: TemplatesScreen },
  ],
});
