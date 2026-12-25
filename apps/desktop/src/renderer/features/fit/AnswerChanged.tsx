/**
 * At the end of the top bar, on every screen: the model lines whose answer has changed, or whose tuned
 * model no longer pays, until somebody has read it (FIT-14). Nothing when there are none.
 */
import { unwrap } from '@nexgile/api-client';
import { Icon, MenuButton, useRequest } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { useOpenProject } from '../../app/projects';
import { type Alert, TOPICS } from './watch/words';

const ALL_TOPICS = [...TOPICS, 'projects.changed'];

export function AnswerChanged() {
  const { projectId } = useOpenProject();
  return projectId && <InProject key={projectId} projectId={projectId} />;
}

function InProject({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const params = { query: { project_id: projectId } };
  const found = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/fit/alerts', { params, signal })),
    [projectId],
  );
  useLiveReload(ALL_TOPICS, found.reload);
  // the fit check itself says what went wrong
  if (found.status !== 'ready') return null;
  const [first, ...others] = found.data;
  if (!first) return null;
  const pathOf = (it: Alert) =>
    `/fit?${new URLSearchParams({ project: projectId, line: it.line_id, part: 'watch' })}`;
  if (others.length === 0)
    return (
      <a href={`#${pathOf(first)}`} className="fit-overruled" title={wordsOf(first)}>
        <Icon name="stateWarn" />
        <span className="nx-sr">{wordsOf(first)}</span>
        <span aria-hidden="true">Fit check: {first.line_name}</span>
      </a>
    );
  return (
    <MenuButton
      label={`Fit check: news for ${found.data.length} model lines`}
      icon="stateWarn"
      items={found.data.map((it) => ({
        label: wordsOf(it),
        onSelect: () => void navigate(pathOf(it)),
      }))}
    />
  );
}

const wordsOf = (it: Alert): string => `${it.line_name}: ${it.headline}`;
