import { defineFeature } from '../../app/feature';
import { PublishScreen } from './PublishScreen';
import './publishing.css';

/** Hands a version of this computer to a team server, and shows on the server where a version came from. */
export default defineFeature({
  module: 'publishing',
  routes: [{ path: '/publishing/versions/:id', title: 'Publish a version', screen: PublishScreen }],
});
