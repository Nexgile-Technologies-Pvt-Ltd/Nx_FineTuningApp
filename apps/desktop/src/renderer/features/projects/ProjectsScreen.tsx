/** Every project of this workspace. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  formatDateTime,
  PageHeader,
  StatusLabel,
  Toolbar,
  useCursorRows,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { useRights } from '../../app/rights';
import { NoRole } from './parts';
import { ProjectForm } from './forms';
import { PractiseButton } from './guide/Practise';
import { useProjectList } from './use-project-list';
import { money, type Project, projectPath } from './words';

const columns: Array<Column<Project>> = [
  { id: 'name', header: 'Name', cell: (one) => <bdi>{one.name}</bdi>, minWidth: 14, grow: 3 },
  {
    id: 'unit',
    header: 'Business unit',
    cell: (one) => <bdi>{one.business_unit}</bdi>,
    minWidth: 10,
    grow: 2,
  },
  { id: 'owner', header: 'Owner', cell: (one) => <bdi>{one.owner_name}</bdi>, minWidth: 10 },
  { id: 'budget', header: 'Budget', cell: (one) => money(one.budget), align: 'end', minWidth: 8 },
  { id: 'changed', header: 'Changed', cell: (one) => formatDateTime(one.updated_at), minWidth: 12 },
  {
    id: 'state',
    header: 'State',
    cell: (one) =>
      one.archived_at ? (
        <StatusLabel tone="quiet" icon="stateOff">
          Archived
        </StatusLabel>
      ) : one.is_sample ? (
        <StatusLabel tone="info">Practice</StatusLabel>
      ) : (
        <StatusLabel tone="good">In use</StatusLabel>
      ),
    minWidth: 8,
  },
];

export function ProjectsScreen() {
  const navigate = useNavigate();
  const list = useProjectList();
  const [archived, setArchived] = useState(false);
  const [adding, setAdding] = useState(false);
  const rows = useCursorRows<Project>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/projects', {
          params: { query: { limit, archived, ...(cursor ? { cursor } : {}) } },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [archived],
  );
  const mayAdd = useRights()('manage', null);
  const add = (
    <Button variant="primary" icon="add" onClick={() => setAdding(true)}>
      Create a project
    </Button>
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="All projects"
        actions={
          mayAdd && (
            <>
              <PractiseButton label="Open the practice project" />
              {add}
            </>
          )
        }
      >
        One project for each business unit. What belongs to one is never shown in another.
      </PageHeader>
      <Toolbar label="Filters">
        <CheckboxField label="Show archived ones too" checked={archived} onChange={setArchived} />
      </Toolbar>
      <DataTable
        label="Projects"
        columns={columns}
        rows={rows}
        rowId={(one) => one.id}
        onOpenRow={(one) => void navigate(projectPath(one.id))}
        whenEmpty={
          mayAdd ? (
            <EmptyState title="No project yet" action={add}>
              A project keeps the documents, datasets, models and costs of one business unit apart
              from all others.
            </EmptyState>
          ) : (
            <NoRole />
          )
        }
      />
      <Dialog open={adding} title="Create a project" onClose={() => setAdding(false)}>
        <ProjectForm
          project={null}
          onSaved={(project) => {
            list.reload();
            void navigate(projectPath(project.id));
          }}
          onCancel={() => setAdding(false)}
        />
      </Dialog>
    </div>
  );
}
