/** What helps the leak tests of a model line: marker rows, and texts that may come back (EVL-11). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  ErrorState,
  formatDateTime,
  formatNumber,
  Load,
  PageHeader,
  type Problem,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import './evaluation.css';
import { ExceptionDialog } from './ExceptionDialog';

/** Enough to see whether single rows stay, and too few to change what the model learns. */
const MARKERS = 10;

type Marked = Schemas['MarkedDatasetEntry'];
type Exception = Schemas['LeakException'];

export function LeakSettingsScreen({ params }: ScreenProps) {
  const line = params['lineId'] ?? '';
  return (
    <div className="nx-stack">
      <PageHeader
        title="What helps a leak test"
        trail={<Link to={`/evaluation?line=${line}`}>Test sets</Link>}
      >
        A leak test looks for training data that a model gives away. You start it on the page with
        the release check of a version.
      </PageHeader>
      <MarkerRows line={line} />
      <Exceptions line={line} />
    </div>
  );
}

function MarkerRows({ line }: { line: string }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const path = { params: { path: { line_id: line } } };
  const datasets = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/evaluation/lines/{line_id}/marker-rows', { ...path, signal })),
    [line],
  );

  async function add(id: string) {
    setBusy(id);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/evaluation/lines/{line_id}/marker-rows', {
          ...path,
          body: { dataset_version_id: id, count: MARKERS },
        }),
      );
      if (datasets.status === 'ready') datasets.reload();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }

  const columns: ReadonlyArray<Column<Marked>> = [
    {
      id: 'name',
      header: 'Dataset',
      minWidth: 14,
      grow: 2,
      cell: (row) => (
        <Link to={`/datasets/versions/${row.dataset_version_id}`}>
          <span dir="auto">{row.dataset_name}</span>, version {row.number}
        </Link>
      ),
    },
    {
      id: 'state',
      header: 'State',
      minWidth: 7,
      cell: (row) => (row.is_draft ? 'Draft' : 'Finished'),
    },
    {
      id: 'rows',
      header: 'Rows',
      minWidth: 5,
      grow: 0,
      align: 'end',
      cell: (row) => formatNumber(row.rows),
    },
    {
      id: 'markers',
      header: 'Marker rows',
      minWidth: 12,
      cell: (row) =>
        row.marker_rows > 0 ? (
          <StatusLabel tone="good">{formatNumber(row.marker_rows)} added</StatusLabel>
        ) : (
          <Button
            size="small"
            busy={busy === row.dataset_version_id}
            onClick={() => void add(row.dataset_version_id)}
          >
            Add {MARKERS} marker rows
          </Button>
        ),
    },
  ];
  return (
    <Card title="Marker rows">
      <p>
        A marker row is a made-up question with a secret code as its answer. Nobody can guess the
        code. So when a trained model knows it, the model has learned that single row by heart, and
        it can give away other single rows as well. Add them to a draft before you train with it.
      </p>
      {problem && <ErrorState problem={problem} compact />}
      <Load
        state={datasets}
        loadingLabel="Loading the datasets"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={
          <p className="nx-hint">
            This model line has no draft of a dataset, and no dataset with marker rows.
          </p>
        }
      >
        {(data) => (
          <DataTable
            label="Datasets that can have marker rows"
            layout="fit"
            columns={columns}
            rows={data.items}
            rowId={(row) => row.dataset_version_id}
          />
        )}
      </Load>
    </Card>
  );
}

function Exceptions({ line }: { line: string }) {
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<Exception | null>(null);
  const exceptions = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/lines/{line_id}/leak-exceptions', {
          params: { path: { line_id: line } },
          signal,
        }),
      ),
    [line],
  );
  const reload = () => exceptions.status === 'ready' && exceptions.reload();
  const columns: ReadonlyArray<Column<Exception>> = [
    {
      id: 'text',
      header: 'Text',
      minWidth: 20,
      grow: 4,
      cell: (row) => (
        <p className="ev-text" dir="auto">
          {row.text}
        </p>
      ),
    },
    {
      id: 'reason',
      header: 'Reason',
      minWidth: 12,
      grow: 2,
      cell: (row) => <span dir="auto">{row.reason}</span>,
    },
    { id: 'when', header: 'Added', minWidth: 10, cell: (row) => formatDateTime(row.created_at) },
    {
      id: 'remove',
      header: 'Remove',
      minWidth: 8,
      grow: 0,
      cell: (row) => (
        <Button size="small" onClick={() => setRemoving(row)}>
          Remove
        </Button>
      ),
    },
  ];
  return (
    <Card
      title="Texts that a model may repeat"
      actions={<Button onClick={() => setAdding(true)}>Add a text</Button>}
    >
      <p>
        Laws, standard sentences and other texts that everybody knows are no leak. The reports of
        this model line leave them out, and say how many answers that were.
      </p>
      <Load
        state={exceptions}
        loadingLabel="Loading the texts"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={<p className="nx-hint">The list is empty, so every text counts.</p>}
      >
        {(data) => (
          <DataTable
            label="Texts that a model may repeat"
            layout="fit"
            columns={columns}
            rows={data.items}
            rowId={(row) => row.id}
          />
        )}
      </Load>
      <ExceptionDialog
        text={adding ? '' : null}
        lineId={line}
        onClose={() => setAdding(false)}
        onSaved={reload}
      />
      <ConfirmDialog
        open={removing !== null}
        title="Remove this text from the list?"
        confirmLabel="Remove it"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          await unwrap(
            engine.DELETE('/api/v1/evaluation/leak-exceptions/{exception_id}', {
              params: { path: { exception_id: removing?.id ?? '' } },
            }),
          );
          reload();
        }}
      >
        <p>Every report counts it as a leak again.</p>
      </ConfirmDialog>
    </Card>
  );
}
