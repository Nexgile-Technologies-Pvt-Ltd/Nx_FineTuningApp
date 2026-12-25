import { unwrap } from '@nexgile/api-client';
import { type Loadable, toProblem, useRequest } from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../../app/engine';
import { useLiveReload } from '../../../app/live';
import { useFirstOpenPath } from '../../../app/open-paths';
import { saveFile } from '../../../app/save-file';
import { PIPELINE_TOPICS } from '../Pipeline';
import { useProjectList } from '../use-project-list';
import { type Guide, guidePath, routeOf, type Start, STEP_WORDS, type Step } from './words';

const TOPICS = [...PIPELINE_TOPICS, 'fit', 'compute'];

/** How far one line is. */
export function useGuide(lineId: string): Loadable<Guide> {
  const guide = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}/guide', {
          params: { path: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
  useLiveReload(TOPICS, guide.reload);
  return guide;
}

/** The guide that is open in this project. Null when there is none. */
export function useOpenGuide(projectId: string | null): {
  guide: Guide | null;
  reload: () => void;
} {
  const found = useRequest(
    async (signal) =>
      projectId === null
        ? null
        : (
            await unwrap(
              engine.GET('/api/v1/projects/{project_id}/guide', {
                params: { path: { project_id: projectId } },
                signal,
              }),
            )
          ).guide,
    [projectId],
  );
  useLiveReload(projectId ? TOPICS : [], found.reload);
  return { guide: found.status === 'ready' ? found.data : null, reload: found.reload };
}

/** One change at a time. It says what went wrong, and what is under way. */
export function useAction(): {
  busy: string | null;
  problem: string | null;
  run: (name: string, action: () => Promise<unknown>) => void;
} {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const run = useCallback((name: string, action: () => Promise<unknown>) => {
    setBusy(name);
    setProblem(null);
    action()
      .catch((error: unknown) => {
        const refused = toProblem(error);
        setProblem(`${refused.detail} ${refused.next_step}`);
      })
      .finally(() => setBusy(null));
  }, []);
  return { busy, problem, run };
}

export const changeGuide = (lineId: string, is_open: boolean, starts_from: Start | null = null) =>
  unwrap(
    engine.PUT('/api/v1/projects/lines/{line_id}/guide', {
      params: { path: { line_id: lineId } },
      body: { is_open, starts_from },
    }),
  );

export const sayStep = (lineId: string, step: Step['id'], is_done: boolean) =>
  unwrap(
    engine.PUT('/api/v1/projects/lines/{line_id}/guide/steps/{step}', {
      params: { path: { line_id: lineId, step } },
      body: { is_done },
    }),
  );

export async function savePracticeFile(lineId: string, step: Step['id']): Promise<void> {
  const file = STEP_WORDS[step].file;
  if (!file) return;
  const text = await unwrap(
    engine.GET('/api/v1/projects/lines/{line_id}/guide/files/{name}', {
      params: { path: { line_id: lineId, name: file.name } },
      parseAs: 'text',
    }),
  );
  await saveFile(file.saveAs, new Blob([String(text)], { type: 'text/plain' }));
}

/** Makes the practice project, or finds it again, and opens its guide. */
export function useOpenPractice(): () => Promise<void> {
  const navigate = useNavigate();
  const list = useProjectList();
  return async () => {
    const place = await unwrap(engine.POST('/api/v1/projects/sample'));
    list.reload();
    void navigate(guidePath(place));
  };
}

/** The screen of a step, or null when this version of the app does not have it. */
export function useStepPath(): (guide: Guide, step: Step) => string | null {
  const firstOpen = useFirstOpenPath();
  return useCallback(
    (guide, step) => {
      if (step.screen_path) return step.screen_path;
      const path = STEP_WORDS[step.id].paths.find((one) => firstOpen(routeOf(one)));
      if (!path) return null;
      const query = new URLSearchParams({ project: guide.project_id, line: guide.line_id });
      return `${path.replace(':lineId', guide.line_id)}?${query}`;
    },
    [firstOpen],
  );
}
