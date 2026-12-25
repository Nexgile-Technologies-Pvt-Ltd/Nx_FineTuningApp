import { useRequest } from '@nexgile/ui';
import { loadModels } from './answers';

/** What the models of the catalogue are called. A model that is not there keeps its ID. */
export function useModelName(projectId: string, isNeeded = true): (modelId: string) => string {
  const models = useRequest(
    async (signal) => (isNeeded ? loadModels(projectId, signal) : []),
    [projectId, isNeeded],
  );
  const found = models.status === 'ready' ? models.data : [];
  return (modelId) => found.find((it) => it.id === modelId)?.name ?? modelId;
}
