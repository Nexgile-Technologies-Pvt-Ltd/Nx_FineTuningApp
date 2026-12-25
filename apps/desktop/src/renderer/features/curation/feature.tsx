import { defineFeature } from '../../app/feature';
import { CurationScreen } from './CurationScreen';
import './curation.css';
import { DocumentScreen } from './privacy/DocumentScreen';
import { MarkScreen } from './privacy/MarkScreen';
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
    { path: '/curation/privacy/documents/:id', title: 'Personal data', screen: DocumentScreen },
  ],
});
