/** The open project: its model lines, and what is known about it. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  formatDateTime,
  KeyValueList,
  Load,
  MenuButton,
  type MenuItem,
  Notice,
  PageHeader,
  SearchField,
  StatusLabel,
  Toolbar,
  toProblem,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useOpenProject } from '../../app/projects';
import { useRights } from '../../app/rights';
import { NoRole } from './parts';
import { LineForm, ProjectForm } from './forms';
import { PractiseButton } from './guide/Practise';
import { type Removal, RemoveDialog } from './RemoveDialog';
import { useProjectList } from './use-project-list';
import { type Line, linePath, money, type Project, projectPath, stageLabel } from './words';

const columns: Array<Column<Line>> = [
  { id: 'name', header: 'Name', cell: (line) => <bdi>{line.name}</bdi>, minWidth: 14, grow: 3 },
  { id: 'stage', header: 'Step', cell: (line) => stageLabel(line.stage), minWidth: 14 },
  { id: 'owner', header: 'Owner', cell: (line) => <bdi>{line.owner_name}</bdi>, minWidth: 10 },
  {
    id: 'changed',
    header: 'Changed',
    cell: (line) => formatDateTime(line.updated_at),
    minWidth: 12,
  },
  {
    id: 'state',
    header: 'State',
    cell: (line) =>
      line.archived_at ? (
        <StatusLabel tone="quiet" icon="stateOff">
          Archived
        </StatusLabel>
      ) : (
        <StatusLabel tone="good">In use</StatusLabel>
      ),
    minWidth: 8,
  },
];

export function ProjectScreen({ projectId }: ScreenProps) {
  const { projects } = useOpenProject();
  if (projectId) return <ProjectPage projectId={projectId} />;
  return (
    <div className="nx-stack">
      <PageHeader title="Model lines">One line for each task that a model should do.</PageHeader>
      {projects === null ? (
        <NoProject />
      ) : (
        <Load state={projects} loadingLabel="Loading the projects">
          {() => <NoProject />}
        </Load>
      )}
    </div>
  );
}

/** The very first step in a new workspace. */
function NoProject() {
  const [adding, setAdding] = useState(false);
  const navigate = useNavigate();
  const list = useProjectList();
  const can = useRights();
  if (!can('manage', null)) return <NoRole />;
  return (
    <>
      <EmptyState
        title="No project yet"
        action={
          <div className="projects-guide-actions">
            <Button variant="primary" icon="add" onClick={() => setAdding(true)}>
              Create your first project
            </Button>
            <PractiseButton />
          </div>
        }
      >
        A project belongs to one business unit. It keeps the documents, datasets, models and costs
        of that unit apart from all others.
      </EmptyState>
      <Dialog open={adding} title="Create a project" onClose={() => setAdding(false)}>
        <ProjectForm
          project={null}
          onSaved={(project) => {
            setAdding(false);
            list.reload();
            void navigate(projectPath(project.id));
          }}
          onCancel={() => setAdding(false)}
        />
      </Dialog>
    </>
  );
}

function ProjectPage({ projectId }: { projectId: string }) {
  const project = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/{project_id}', {
          params: { path: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  if (project.status !== 'ready') {
    return (
      <div className="nx-stack">
        <PageHeader title="Model lines" />
        <Load state={project} loadingLabel="Loading the project">
          {() => null}
        </Load>
      </div>
    );
  }
  return <OpenProject project={project.data} onChanged={project.reload} />;
}

function OpenProject({ project, onChanged }: { project: Project; onChanged: () => void }) {
  const navigate = useNavigate();
  const list = useProjectList();
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState(false);
  const [removal, setRemoval] = useState<Removal | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [restoring, setRestoring] = useState(false);
  const archived = project.archived_at !== null;
  const can = useRights();
  const mayManage = can('manage', project.id);

  const changed = () => {
    list.reload();
    onChanged();
  };

  async function restore() {
    setRestoring(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/projects/{project_id}/restore', {
          params: { path: { project_id: project.id } },
        }),
      );
      changed();
    } catch (error) {
      const refused = toProblem(error);
      setProblem(`${refused.detail} ${refused.next_step}`);
    } finally {
      setRestoring(false);
    }
  }

  const add = can('build', project.id) && (
    <Button variant="primary" icon="add" onClick={() => setAdding(true)}>
      Add a model line
    </Button>
  );
  const actions: MenuItem[] = [];
  if (mayManage) {
    actions.push(
      {
        label: 'Change',
        icon: 'edit',
        onSelect: () => setEditing(true),
        blockedReason: archived ? 'Restore the project first.' : null,
      },
      archived
        ? { label: 'Restore', icon: 'refresh', onSelect: () => void restore() }
        : { label: 'Archive', icon: 'archive', onSelect: () => setRemoval('archive') },
    );
  }
  if (can('manage', null)) {
    actions.push({ label: 'Delete', icon: 'trash', onSelect: () => setRemoval('delete') });
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title={project.name}
        actions={
          <>
            {actions.length > 0 && <MenuButton label="Project" items={actions} />}
            {!archived && add}
          </>
        }
      >
        One model line for each task that a model should do.
      </PageHeader>
      {archived && (
        <Notice
          tone="info"
          title="This project is archived"
          action={
            mayManage && (
              <Button size="small" busy={restoring} onClick={() => void restore()}>
                Restore project
              </Button>
            )
          }
        >
          You can read everything. To change something, restore the project first.
        </Notice>
      )}
      {problem && (
        <Notice tone="bad" title="The project was not restored">
          {problem}
        </Notice>
      )}
      <Lines project={project} add={archived ? null : add} />
      <Card title="About this project">
        <KeyValueList
          items={[
            { label: 'Business unit', value: project.business_unit },
            { label: 'Owner', value: project.owner_name },
            { label: 'Cost centre', value: project.cost_centre ?? 'not set' },
            { label: 'Budget', value: money(project.budget) },
            { label: 'Data folder', value: project.data_folder ?? 'not set' },
            { label: 'Created', value: formatDateTime(project.created_at) },
          ]}
        />
      </Card>

      <Dialog open={adding} title="Add a model line" onClose={() => setAdding(false)}>
        <LineForm
          projectId={project.id}
          line={null}
          ownerName={project.owner_name}
          onSaved={(line) => void navigate(linePath(line))}
          onCancel={() => setAdding(false)}
        />
      </Dialog>
      <Dialog open={editing} title="Change the project" onClose={() => setEditing(false)}>
        <ProjectForm
          project={project}
          onSaved={() => {
            setEditing(false);
            changed();
          }}
          onCancel={() => setEditing(false)}
        />
      </Dialog>
      {removal && (
        <RemoveDialog
          kind="project"
          id={project.id}
          name={project.name}
          removal={removal}
          onDone={() => {
            if (removal === 'archive') return changed();
            list.reload();
            void navigate('/projects/all');
          }}
          onClose={() => setRemoval(null)}
        />
      )}
    </div>
  );
}

function Lines({ project, add }: { project: Project; add: React.ReactNode }) {
  const navigate = useNavigate();
  const [search, setSearch] = useState('');
  const [archived, setArchived] = useState(false);
  const rows = useCursorRows<Line>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/projects/{project_id}/lines', {
          params: {
            path: { project_id: project.id },
            query: {
              limit,
              archived,
              ...(cursor ? { cursor } : {}),
              ...(search.trim() ? { text: search.trim() } : {}),
            },
          },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [project.id, project.archived_at, search, archived],
  );
  return (
    <>
      <Toolbar label="Filters">
        <SearchField
          label="Search model lines"
          placeholder="Search model lines"
          value={search}
          onChange={setSearch}
        />
        <CheckboxField label="Show archived ones too" checked={archived} onChange={setArchived} />
      </Toolbar>
      <DataTable
        label="Model lines"
        columns={columns}
        rows={rows}
        rowId={(line) => line.id}
        onOpenRow={(line) => void navigate(linePath(line))}
        whenEmpty={
          search.trim() ? (
            <EmptyState
              title="No model line matches"
              action={<Button onClick={() => setSearch('')}>Clear the search</Button>}
            />
          ) : (
            <EmptyState title="No model lines yet" action={add}>
              Start with one task that people do often and that has a right answer, such as sorting
              claims. The model line then keeps its data, runs, versions, tests and endpoint
              together.
            </EmptyState>
          )
        }
      />
    </>
  );
}
