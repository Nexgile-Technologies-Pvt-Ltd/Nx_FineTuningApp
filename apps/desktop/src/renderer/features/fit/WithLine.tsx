/** Finds the model line that the fit check is about, and lets the user change it. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { EmptyState, Load, SelectField, Toolbar, useRequest } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { NoProject } from './project';

export type Line = Schemas['FitLine'];

export function WithLine(props: { screen: ScreenProps; children: (line: Line) => ReactNode }) {
  const { projectId, query } = props.screen;
  if (!projectId) return <NoProject what="The fit check" />;
  return (
    <Choice projectId={projectId} wanted={query.get('line')}>
      {props.children}
    </Choice>
  );
}

function Choice(props: {
  projectId: string;
  wanted: string | null;
  children: (line: Line) => ReactNode;
}) {
  const { projectId, wanted, children } = props;
  const navigate = useNavigate();
  const lines = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/fit/lines', { params: { query: { project_id: projectId } }, signal }),
      ),
    [projectId],
  );
  const open = (line: string) =>
    void navigate(`/fit?${new URLSearchParams({ project: projectId, line })}`);
  return (
    <Load
      state={lines}
      loadingLabel="Loading the model lines"
      isEmpty={(data) => data.length === 0}
      whenEmpty={
        <EmptyState title="This project has no model line yet">
          A model line holds everything for one capability, such as claims triage. Create one in the
          project, then come back to check whether tuning is worth it.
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
                <SelectField<string>
                  label="Model line"
                  value={line.id}
                  onChange={open}
                  options={data.map((it) => ({
                    value: it.id,
                    label: it.is_archived ? `${it.name} (archived)` : it.name,
                  }))}
                />
              </Toolbar>
            )}
            {children(line)}
          </div>
        );
      }}
    </Load>
  );
}
