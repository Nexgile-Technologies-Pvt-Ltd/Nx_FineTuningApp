import { unwrap } from '@nexgile/api-client';
import { engine } from '../../app/engine';
import { defineFeature } from '../../app/feature';
import { AboveScreens } from './guide/GuideBar';
import { GuideScreen } from './guide/GuideScreen';
import { HomeScreen } from './HomeScreen';
import { LineScreen } from './LineScreen';
import { ProjectScreen } from './ProjectScreen';
import { ProjectsScreen } from './ProjectsScreen';
import { MessagesCard, MessagesScreen } from './messages/MessagesScreen';
import { MESSAGES_PATH } from './messages/words';
import { linePath } from './words';

export default defineFeature({
  module: 'projects',
  menu: [
    { label: 'Home', icon: 'home', path: '/', group: 'home', order: 10 },
    { label: 'Model lines', icon: 'folder', path: '/projects', group: 'home', order: 20 },
    { label: 'All projects', icon: 'archive', path: '/projects/all', group: 'home', order: 30 },
    {
      label: 'Messages',
      icon: 'attach',
      path: MESSAGES_PATH,
      group: 'system',
      order: 25,
      needs: 'manage',
    },
  ],
  routes: [
    { path: '/', title: 'Home', screen: HomeScreen },
    { path: '/projects', title: 'Model lines', screen: ProjectScreen },
    { path: '/projects/all', title: 'All projects', screen: ProjectsScreen },
    { path: '/projects/lines/:id', title: 'Model line', screen: LineScreen },
    { path: '/projects/lines/:id/guide', title: 'Guide', screen: GuideScreen },
    { path: MESSAGES_PATH, title: 'Messages', screen: MessagesScreen },
  ],
  about: MessagesCard,
  aboveScreens: AboveScreens,
  search: async (query, { projectId, signal }) => {
    if (!projectId) return [];
    const found = await unwrap(
      engine.GET('/api/v1/projects/{project_id}/lines', {
        params: {
          path: { project_id: projectId },
          query: { text: query, archived: true, limit: 10 },
        },
        signal,
      }),
    );
    return found.items.map((line) => ({
      kind: 'Model line',
      label: line.name,
      note: line.archived_at ? 'Archived' : line.task_description,
      path: linePath(line),
    }));
  },
});
