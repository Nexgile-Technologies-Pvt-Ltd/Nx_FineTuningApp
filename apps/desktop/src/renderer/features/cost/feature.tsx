import { defineFeature } from '../../app/feature';
import { CostScreen } from './CostScreen';
import { MonthScreen } from './months/MonthScreen';

/** What the work costs, who it is for, the budgets that stop it in time, and what finance gets. */
export default defineFeature({
  module: 'cost',
  menu: [{ label: 'Costs', icon: 'chart', path: '/cost', group: 'money', order: 30 }],
  routes: [
    { path: '/cost', title: 'Costs', screen: CostScreen },
    { path: '/cost/months/:month', title: 'Month for finance', screen: MonthScreen },
  ],
});
