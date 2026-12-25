import { defineFeature } from '../../app/feature';
import { PricesScreen } from './PricesScreen';

/** The price book: what models and GPUs cost, from when, and where the price was read. */
export default defineFeature({
  module: 'pricing',
  menu: [{ label: 'Prices', icon: 'table', path: '/pricing', group: 'money', order: 40 }],
  routes: [{ path: '/pricing', title: 'Prices', screen: PricesScreen }],
});
