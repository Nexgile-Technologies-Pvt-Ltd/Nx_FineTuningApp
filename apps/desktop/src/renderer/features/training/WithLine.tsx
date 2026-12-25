/** Finds the model line that a screen is about, and lets the user change it. */
import { unwrap } from '@nexgile/api-client';
import { EmptyState, Load, SelectField, Toolbar, useRequest } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { placeOf } from './data';

export function WithLine(props: {
  /** The path of the screen, for the address after a change. */
  path: string;
  screen: ScreenProps;
  children: (projectId: string, lineId: string) => ReactNode;
}) {
  const { path, screen, children } = props;
  // The frame says which project is open. Tests and old links name it in the address.
  const projectId = screen.projectId ?? screen.query.get('project');
  const wanted = screen.query.get('line');
  const navigate = useNavigate();
  const lines = useRequest(
    async (signal) =>
      projectId === null
        ? []
        : unwrap(
            engine.GET('/api/v1/training/lines', {
              params: { query: { project_id: projectId } },
              signal,
            }),
          ),
    [projectId],
  );
  if (projectId === null)
    return (
      <EmptyState title="No project is open">
        Training belongs to a model line of a project. Open a project first.
      </EmptyState>
    );
  return (
    <Load
      state={lines}
      loadingLabel="Loading model lines"
      isEmpty={(data) => data.length === 0}
      whenEmpty={
        <EmptyState title="This project has no model line yet">
          A model line holds everything for one capability, such as claims triage. Create one in the
          project, then come back to train a model for it.
        </EmptyState>
      }
    >
      {(data) => {
        const line = data.find((it) => it.id === wanted) ?? data[0];
        if (!line) return null;
        return (
          <div className="nx-stack">
            {data.length > 1 && (
              <Toolbar label="Model line">
                <SelectField
                  label="Model line"
                  value={line.id}
                  options={data.map((it) => ({ value: it.id, label: it.name }))}
                  onChange={(id) => void navigate(`${path}?${placeOf(projectId, id)}`)}
                />
              </Toolbar>
            )}
            {children(projectId, line.id)}
          </div>
        );
      }}
    </Load>
  );
}
