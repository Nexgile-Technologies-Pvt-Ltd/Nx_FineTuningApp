/** All dataset versions of a model line, a project or the workspace. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  formatNumber,
  Notice,
  PageHeader,
  plural,
  TextField,
  useCursorRows,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { page, type Version } from './api';
import './datasets.css';
import { VersionState } from './labels';

const columns: ReadonlyArray<Column<Version>> = [
  { id: 'name', header: 'Dataset', cell: (it) => it.dataset_name, minWidth: 14, grow: 3 },
  { id: 'number', header: 'Version', cell: (it) => it.number, align: 'end', minWidth: 5 },
  { id: 'state', header: 'State', cell: (it) => <VersionState state={it.state} />, minWidth: 7 },
  {
    id: 'rows',
    header: 'Rows',
    cell: (it) => formatNumber(it.row_count),
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'synthetic',
    header: 'Made-up rows',
    cell: (it) => formatNumber(it.synthetic_count),
    align: 'end',
    minWidth: 7,
  },
  { id: 'created', header: 'Created', cell: (it) => formatDateTime(it.created_at), minWidth: 11 },
];

function NewDataset(props: {
  projectId: string;
  lineId: string | null;
  onSaved: (version: Version) => void;
  onCancel: () => void;
}) {
  const form = useForm({
    initial: { name: '' },
    validate: (values) => ({ name: values.name.trim() ? null : 'Enter a name.' }),
    onSubmit: async (values) => {
      props.onSaved(
        await unwrap(
          engine.POST('/api/v1/datasets/versions', {
            body: { project_id: props.projectId, line_id: props.lineId, name: values.name.trim() },
          }),
        ),
      );
    },
  });
  return (
    <Form form={form} submitLabel="Create dataset" onCancel={props.onCancel}>
      <TextField
        label="Name"
        hint="What the rows are about, for example “Claims questions”."
        maxLength={200}
        {...form.field('name')}
      />
    </Form>
  );
}

/** On a team server, several experts judge rows together. These wait for the person who is here. */
function WaitingForMe({ projectId }: { projectId: string }) {
  const work = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/shared-review/mine', {
          params: { query: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  if (work.status !== 'ready' || work.data.length === 0) return null;
  return (
    <Notice tone="info" title="Rows wait for you">
      <ul className="ds-plain">
        {work.data.map((it) => (
          <li key={it.version_id}>
            <Link to={`/datasets/versions/${it.version_id}/shared-review`}>
              {it.dataset_name}, version {it.number}
            </Link>
            :{' '}
            {[
              it.open > 0 && `${plural(it.open, 'row', 'rows')} to judge`,
              it.late > 0 && `${formatNumber(it.late)} of them late`,
              it.to_decide > 0 && `${plural(it.to_decide, 'row', 'rows')} to decide about`,
              it.due_at && `the first until ${formatDateTime(it.due_at)}`,
            ]
              .filter(Boolean)
              .join(', ')}
          </li>
        ))}
      </ul>
    </Notice>
  );
}

export function DatasetsScreen({ query, projectId: opened }: ScreenProps) {
  const navigate = useNavigate();
  const projectId = query.get('project') ?? opened ?? null;
  const lineId = query.get('line');
  const [adding, setAdding] = useState(false);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const rows = useCursorRows<Version>(
    ({ cursor, limit, signal }) =>
      page(
        engine.GET('/api/v1/datasets/versions', {
          params: { query: { project_id: projectId, line_id: lineId, cursor, limit } },
          signal,
        }),
      ),
    [projectId, lineId],
  );
  const open = (id: string) => void navigate(`/datasets/versions/${id}`);
  const add = (
    <Button
      variant="primary"
      icon="add"
      blockedReason={projectId ? null : 'Choose a project first. A dataset belongs to one.'}
      onClick={() => setAdding(true)}
    >
      New dataset
    </Button>
  );
  // The older of the two versions is the one to compare with.
  const chosen = Array.from({ length: rows.count }, (_, index) => rows.at(index))
    .filter((it): it is Version => it !== undefined && selected.has(it.id))
    .sort((a, b) => a.created_at.localeCompare(b.created_at));
  const [older, newer] = chosen;

  return (
    <div className="nx-stack">
      <PageHeader title="Datasets" actions={add}>
        The questions and answers that a model learns from, in versions. A frozen version never
        changes.
      </PageHeader>
      {projectId && <WaitingForMe projectId={projectId} />}
      <DataTable
        label="Dataset versions"
        columns={columns}
        rows={rows}
        rowId={(it) => it.id}
        onOpenRow={(it) => open(it.id)}
        selected={selected}
        onSelectedChange={setSelected}
        selectionActions={
          <Button
            size="small"
            blockedReason={chosen.length === 2 ? null : 'Choose two versions to compare them.'}
            onClick={() =>
              older && newer && void navigate(`/datasets/compare?old=${older.id}&new=${newer.id}`)
            }
          >
            Compare versions
          </Button>
        }
        whenEmpty={
          <EmptyState title="No datasets yet" action={add}>
            A dataset holds the examples that a model is trained on, and the test rows that are kept
            apart from them.
          </EmptyState>
        }
      />
      <Dialog open={adding} title="New dataset" size="small" onClose={() => setAdding(false)}>
        {projectId && (
          <NewDataset
            projectId={projectId}
            lineId={lineId}
            onCancel={() => setAdding(false)}
            onSaved={(version) => open(version.id)}
          />
        )}
      </Dialog>
    </div>
  );
}
