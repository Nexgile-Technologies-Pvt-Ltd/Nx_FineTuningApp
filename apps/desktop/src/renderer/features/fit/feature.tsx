import { defineFeature } from '../../app/feature';
import { FitScreen } from './FitScreen';
import { OverruledNow } from './OverruledNow';
import { ImportUsageScreen } from './usage/ImportUsageScreen';
import { UsageScreen } from './usage/UsageScreen';

/** Whether tuning is worth it, and the token use that the answer rests on. */
export default defineFeature({
  module: 'fit',
  menu: [
    { label: 'Fit check', icon: 'check', path: '/fit', group: 'money', order: 10 },
    { label: 'Token use', icon: 'chart', path: '/fit/usage', group: 'money', order: 20 },
  ],
  routes: [
    { path: '/fit', title: 'Fit check', screen: FitScreen },
    { path: '/fit/usage', title: 'Token use', screen: UsageScreen },
    { path: '/fit/usage/import', title: 'Import token use', screen: ImportUsageScreen },
  ],
  topBar: OverruledNow,
});
