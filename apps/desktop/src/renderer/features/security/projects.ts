/** The names of the projects, for screens that get only their IDs from the engine. */
import { useOpenProject } from '../../app/projects';

export function useProjectNames(): {
  all: Array<{ id: string; name: string }>;
  nameOf: (id: string) => string;
} {
  const { projects } = useOpenProject();
  const all = projects?.status === 'ready' ? [...projects.data] : [];
  return { all, nameOf: (id) => all.find((one) => one.id === id)?.name ?? id };
}
