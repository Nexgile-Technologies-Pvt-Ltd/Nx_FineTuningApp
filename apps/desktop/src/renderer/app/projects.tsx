/** Which project is open. Every screen and every search shows only this one. */
import type { Loadable } from '@nexgile/ui';
import { createContext, type ReactNode, useCallback, useContext, useMemo, useState } from 'react';

export interface ProjectChoice {
  id: string;
  name: string;
  businessUnit: string;
  archived: boolean;
  /** The practice project. Everything in it is made up. */
  sample: boolean;
}

interface OpenProject {
  /** Null when there is no project yet. */
  projectId: string | null;
  /** Null when the `projects` module is off. */
  projects: Loadable<readonly ProjectChoice[]> | null;
  open: (projectId: string) => void;
}

const KEY = 'nx.project';

const OpenProjectContext = createContext<OpenProject>({
  projectId: null,
  projects: null,
  open: () => undefined,
});

export function OpenProjectProvider(props: {
  projects: OpenProject['projects'];
  children: ReactNode;
}) {
  const { projects, children } = props;
  const [wanted, setWanted] = useState(() => localStorage.getItem(KEY));
  const open = useCallback((projectId: string) => {
    localStorage.setItem(KEY, projectId);
    setWanted(projectId);
  }, []);
  const known = projects?.status === 'ready' ? projects.data : [];
  // The last one, when it is still there. Otherwise the first that is in use.
  const project =
    known.find((one) => one.id === wanted) ?? known.find((one) => !one.archived) ?? known[0];
  const projectId = project?.id ?? null;
  const value = useMemo(() => ({ projectId, projects, open }), [projectId, projects, open]);
  return <OpenProjectContext value={value}>{children}</OpenProjectContext>;
}

export function useOpenProject(): OpenProject {
  return useContext(OpenProjectContext);
}
