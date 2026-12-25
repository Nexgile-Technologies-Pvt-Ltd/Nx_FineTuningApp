/**
 * At the end of the top bar, on every screen: the model lines of the open project for which somebody
 * has overruled a "no" (FIT-12). Nothing when there are none.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { formatDate, Icon, MenuButton, useRequest } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { useOpenProject } from '../../app/projects';

type Active = Schemas['FitActiveOverride'];

const TOPICS = ['fit.override_changed', 'fit.verdict_decided', 'projects.changed'];

export function OverruledNow() {
  const { projectId } = useOpenProject();
  return projectId && <InProject key={projectId} projectId={projectId} />;
}

function InProject({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const params = { query: { project_id: projectId } };
  const found = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/fit/overrides/active', { params, signal })),
    [projectId],
  );
  useLiveReload(TOPICS, found.reload);
  // the fit check itself says what went wrong
  if (found.status !== 'ready') return null;
  const [first, ...others] = found.data;
  if (!first) return null;
  const pathOf = (it: Active) =>
    `/fit?${new URLSearchParams({ project: projectId, line: it.line_id })}`;
  if (others.length === 0)
    return (
      <a href={`#${pathOf(first)}`} className="fit-overruled" title={wordsOf(first)}>
        <Icon name="stateWarn" />
        <span className="nx-sr">{wordsOf(first)}</span>
        <span aria-hidden="true">“No” overruled: {first.line_name}</span>
      </a>
    );
  return (
    <MenuButton
      label={`“No” overruled for ${found.data.length} model lines`}
      icon="stateWarn"
      items={found.data.map((it) => ({
        label: wordsOf(it),
        onSelect: () => void navigate(pathOf(it)),
      }))}
    />
  );
}

const wordsOf = (it: Active): string =>
  `${it.line_name}: ${it.approver} overruled the “no” of the fit check until ${formatDate(it.ends_on)}`;
