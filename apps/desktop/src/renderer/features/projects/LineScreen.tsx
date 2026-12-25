/** Everything that belongs to one model line, in one place (WS-2). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  Dialog,
  formatDateTime,
  KeyValueList,
  Load,
  MenuButton,
  type MenuItem,
  Notice,
  PageHeader,
  Tabs,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';

import { LineForm } from './forms';
import { guidePath } from './guide/words';
import { LineCompare } from './compare/LineCompare';
import { LineData } from './LineData';
import { PipelineDiagram, StageTracker, usePipeline } from './Pipeline';
import { LineParts } from './parts';
import { type Removal, RemoveDialog } from './RemoveDialog';
import { RunLog } from './RunLog';
import { LineOverTime } from './timeline/LineOverTime';
import { type Line, linePath, projectPath, stageLabel } from './words';
import './projects.css';

const VIEWS = [
  { id: 'overview', label: 'Overview' },
  { id: 'pipeline', label: 'Pipeline' },
  { id: 'data', label: 'Data' },
  { id: 'time', label: 'Over time' },
  { id: 'compare', label: 'Compare' },
  { id: 'log', label: 'Run log' },
] as const;
type View = (typeof VIEWS)[number]['id'];

export function LineScreen({ params, projectId }: ScreenProps) {
  const id = params.id ?? '';
  const navigate = useNavigate();
  const line = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}', {
          params: { path: { line_id: id } },
          signal,
        }),
      ),
    [id],
  );
  const elsewhere =
    line.status === 'ready' && line.data.project_id !== projectId ? line.data : null;
  useEffect(() => {
    // The project at the top must always be the one that this line belongs to.
    if (elsewhere) void navigate(linePath(elsewhere), { replace: true });
  }, [elsewhere, navigate]);

  if (line.status !== 'ready' || elsewhere) {
    return (
      <div className="nx-stack">
        <PageHeader title="Model line" trail={<Link to="/projects">Model lines</Link>} />
        <Load state={line} loadingLabel="Loading the model line">
          {() => null}
        </Load>
      </div>
    );
  }
  return <OpenLine key={line.data.id} line={line.data} onChanged={line.reload} />;
}

function OpenLine({ line, onChanged }: { line: Line; onChanged: () => void }) {
  const navigate = useNavigate();
  const [editing, setEditing] = useState(false);
  const [removal, setRemoval] = useState<Removal | null>(null);
  const [restoring, setRestoring] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const home = projectPath(line.project_id);
  const can = useRights();
  const mayBuild = can('build', line.project_id);
  const pipeline = usePipeline(line.id);
  const [query, setQuery] = useSearchParams();
  const view = VIEWS.find((one) => one.id === query.get('view'))?.id ?? 'overview';

  async function restore() {
    setRestoring(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/projects/lines/{line_id}/restore', {
          params: { path: { line_id: line.id } },
        }),
      );
      onChanged();
    } catch (error) {
      const refused = toProblem(error);
      setProblem(`${refused.detail} ${refused.next_step}`);
    } finally {
      setRestoring(false);
    }
  }

  const actions: MenuItem[] = [];
  if (mayBuild) {
    actions.push(
      {
        label: 'Change',
        icon: 'edit',
        onSelect: () => setEditing(true),
        blockedReason: line.read_only_reason,
      },
      line.archived_at
        ? { label: 'Restore', icon: 'refresh', onSelect: () => void restore() }
        : {
            label: 'Archive',
            icon: 'archive',
            onSelect: () => setRemoval('archive'),
            blockedReason: line.read_only_reason,
          },
    );
  }
  if (can('manage', line.project_id)) {
    actions.push({ label: 'Delete', icon: 'trash', onSelect: () => setRemoval('delete') });
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title={line.name}
        trail={<Link to={home}>Model lines</Link>}
        actions={
          <>
            {!line.read_only_reason && (
              <Button
                icon="play"
                onClick={() =>
                  void navigate(guidePath({ line_id: line.id, project_id: line.project_id }))
                }
              >
                Guide
              </Button>
            )}
            {actions.length > 0 && <MenuButton label="Model line" items={actions} />}
          </>
        }
      />
      {line.read_only_reason && (
        <Notice
          tone="info"
          title="Read-only"
          action={
            line.archived_at ? (
              mayBuild && (
                <Button size="small" busy={restoring} onClick={() => void restore()}>
                  Restore model line
                </Button>
              )
            ) : (
              <Link to={home}>Open the project</Link>
            )
          }
        >
          <span dir="auto">{line.read_only_reason}</span>
        </Notice>
      )}
      {problem && (
        <Notice tone="bad" title="The model line was not restored">
          {problem}
        </Notice>
      )}
      <StageTracker pipeline={pipeline} />
      <Tabs<View>
        label="Views of the model line"
        tabs={VIEWS}
        active={view}
        onChange={(next) =>
          setQuery(
            (old) => {
              const changed = new URLSearchParams(old);
              changed.set('view', next);
              return changed;
            },
            { replace: true },
          )
        }
      >
        {view === 'overview' && <Overview line={line} />}
        {view === 'pipeline' && <PipelineDiagram pipeline={pipeline} />}
        {view === 'data' && <LineData line={line} />}
        {view === 'time' && <LineOverTime line={line} />}
        {view === 'compare' && <LineCompare line={line} />}
        {view === 'log' && <RunLog line={line} />}
      </Tabs>

      <Dialog open={editing} title="Change the model line" onClose={() => setEditing(false)}>
        <LineForm
          projectId={line.project_id}
          line={line}
          onSaved={() => {
            setEditing(false);
            onChanged();
          }}
          onCancel={() => setEditing(false)}
        />
      </Dialog>
      {removal && (
        <RemoveDialog
          kind="line"
          id={line.id}
          name={line.name}
          removal={removal}
          onDone={() => (removal === 'archive' ? onChanged() : void navigate(home))}
          onClose={() => setRemoval(null)}
        />
      )}
    </div>
  );
}

function Overview({ line }: { line: Line }) {
  return (
    <div className="nx-stack">
      <Card title="Task">
        <p className="projects-task" dir="auto">
          {line.task_description}
        </p>
        <KeyValueList
          items={[
            { label: 'Step', value: stageLabel(line.stage) },
            { label: 'Owner', value: line.owner_name },
            { label: 'Created', value: formatDateTime(line.created_at) },
            { label: 'Changed', value: formatDateTime(line.updated_at) },
          ]}
        />
      </Card>
      <LineParts line={line} />
    </div>
  );
}
