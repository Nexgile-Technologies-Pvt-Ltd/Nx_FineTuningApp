/** Every model line with the version that answers its real users. */
import { unwrap } from '@nexgile/api-client';
import { DataTable, EmptyState, Load, PageHeader, StatusLabel, useRequest } from '@nexgile/ui';
import { useEffect } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { isSwitching, type LiveLine, nameOf, STATES, SWITCHES } from './words';

const LOOK_MS = { moving: 1000, quiet: 10_000 };

export function LiveLinesScreen({ projectId = null }: ScreenProps) {
  const lines = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/serving/lines', {
          params: { query: projectId ? { project_id: projectId } : {} },
          signal,
        }),
      ),
    [projectId],
  );
  const { reload } = lines;
  const isMoving =
    lines.status === 'ready' && lines.data.items.some((line) => isSwitching(line.last_switch));
  useEffect(() => {
    const timer = setInterval(reload, isMoving ? LOOK_MS.moving : LOOK_MS.quiet);
    return () => clearInterval(timer);
  }, [isMoving, reload]);

  return (
    <>
      <PageHeader title="Live versions">
        The version of each model line that answers real users. Only a version that has passed its
        release check can be switched on.
      </PageHeader>
      <Load
        state={lines}
        loadingLabel="Loading the model lines"
        isEmpty={({ items }) => items.length === 0}
        whenEmpty={
          <EmptyState title="No model line yet">
            Make a project with a model line first. Train, evaluate and release a version, then
            switch it on here.
          </EmptyState>
        }
      >
        {({ items }) => (
          <DataTable
            label="Model lines"
            layout="fit"
            rows={items}
            rowId={(line) => line.line_id}
            columns={[
              {
                id: 'line',
                header: 'Model line',
                cell: (line) => (
                  <Link to={`/serving/live/${line.line_id}`} dir="auto">
                    {line.line_name}
                  </Link>
                ),
                sortValue: (line) => line.line_name,
              },
              {
                id: 'project',
                header: 'Project',
                cell: (line) => <span dir="auto">{line.project_name}</span>,
                sortValue: (line) => line.project_name,
              },
              { id: 'live', header: 'Answers real users', cell: (line) => <Live line={line} /> },
              {
                id: 'back',
                header: 'Way back',
                cell: ({ way_back: back }) =>
                  back ? `${back.name}${back.ready_until ? ', still loaded' : ''}` : 'None',
              },
              {
                id: 'switch',
                header: 'Last change',
                cell: ({ last_switch: last }) =>
                  last ? `${nameOf(last)}: ${SWITCHES[last.state].word}` : 'None',
              },
            ]}
          />
        )}
      </Load>
    </>
  );
}

function Live({ line: { live } }: { line: LiveLine }) {
  if (!live) return <StatusLabel tone="quiet">No version</StatusLabel>;
  const { tone, word } = STATES[live.state];
  return (
    <>
      {live.name} <StatusLabel tone={tone}>{word}</StatusLabel>
    </>
  );
}
