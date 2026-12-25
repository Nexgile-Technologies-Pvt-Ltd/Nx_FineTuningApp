import { defineFeature } from '../../app/feature';
import { ChatScreen } from './ChatScreen';
import { ServersScreen } from './ServersScreen';

/** The models that answer on this computer, and a chat to try them. */
export default defineFeature({
  module: 'serving',
  menu: [
    { label: 'Test chat', icon: 'play', path: '/serving/chat', group: 'models', order: 55 },
    { label: 'Model servers', icon: 'computer', path: '/serving', group: 'live', order: 40 },
  ],
  routes: [
    { path: '/serving', title: 'Model servers', screen: ServersScreen },
    // `?version=<id>` opens the chat with that version at once.
    { path: '/serving/chat', title: 'Test chat', screen: ChatScreen },
  ],
});
