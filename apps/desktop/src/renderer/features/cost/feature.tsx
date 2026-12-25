import { defineFeature } from '../../app/feature';
import { CostScreen } from './CostScreen';

/** What the work costs, who it is for, and the budgets that stop it in time. */
export default defineFeature({
  module: 'cost',
  menu: [{ label: 'Costs', icon: 'chart', path: '/cost', group: 'money', order: 30 }],
  routes: [{ path: '/cost', title: 'Costs', screen: CostScreen }],
});
