import { useOpenProject } from '../../app/projects';

/** Tells the frame that a project was added, renamed, archived or deleted. */
export function useProjectList(): { reload: () => void } {
  const { projects } = useOpenProject();
  return { reload: () => projects && 'reload' in projects && projects.reload() };
}
