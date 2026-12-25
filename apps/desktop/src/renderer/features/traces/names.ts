import { useRequest } from '@nexgile/ui';
import type { Agent, Choices } from './requests';
import { loadAgents, loadChoices } from './requests';

export interface Names {
  agents: Record<string, string>;
  choices: Choices | null;
  list: readonly Agent[];
}

/** What agents, versions and lines are called. Until it is there, a screen shows IDs. */
export function useNames(projectId: string): Names {
  const agents = useRequest((signal) => loadAgents(projectId, signal), [projectId]);
  const choices = useRequest((signal) => loadChoices(projectId, signal), [projectId]);
  const list = agents.status === 'ready' ? agents.data.agents : [];
  return {
    list,
    agents: Object.fromEntries(list.map((it) => [it.agent_id, it.agent_name])),
    choices: choices.status === 'ready' ? choices.data : null,
  };
}
