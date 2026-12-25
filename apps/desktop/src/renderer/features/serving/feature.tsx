import { defineFeature } from '../../app/feature';
import { BuildsScreen } from './BuildsScreen';
import { ChatScreen } from './ChatScreen';
import { GuardrailsScreen } from './GuardrailsScreen';
import { LiveLineScreen } from './LiveLineScreen';
import { LiveLinesScreen } from './LiveLinesScreen';
import { OutsideScreen } from './OutsideScreen';
import { ServersScreen } from './ServersScreen';

/** The models that answer on this computer, a chat to try them, and which version is live. */
export default defineFeature({
  module: 'serving',
  menu: [
    { label: 'Test chat', icon: 'play', path: '/serving/chat', group: 'models', order: 55 },
    { label: 'Live versions', icon: 'check', path: '/serving/live', group: 'live', order: 35 },
    { label: 'Model servers', icon: 'computer', path: '/serving', group: 'live', order: 40 },
    { label: 'Other places', icon: 'cloud', path: '/serving/outside', group: 'live', order: 45 },
  ],
  routes: [
    { path: '/serving', title: 'Model servers', screen: ServersScreen },
    { path: '/serving/live', title: 'Live versions', screen: LiveLinesScreen },
    { path: '/serving/live/:lineId', title: 'Live version', screen: LiveLineScreen },
    { path: '/serving/live/:lineId/guardrails', title: 'Guardrails', screen: GuardrailsScreen },
    { path: '/serving/builds/:versionId', title: 'Smaller builds', screen: BuildsScreen },
    // `?line=<id>` begins to send a version of that model line.
    { path: '/serving/outside', title: 'Other places', screen: OutsideScreen },
    // `?version=<id>` opens the chat with that version at once.
    { path: '/serving/chat', title: 'Test chat', screen: ChatScreen },
  ],
});
