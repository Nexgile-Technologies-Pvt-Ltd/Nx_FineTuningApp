/** The graders that a customer wrote, as packages of a project (EVL-13). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  ErrorState,
  FileDrop,
  formatDateTime,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { saveFile } from '../../app/save-file';
import { toCaseFile } from './data';
import './evaluation.css';

type Package = Schemas['StoredPackage'];

const MAX_PACKAGE = 1_000_000;

export function OwnGradersScreen({ params }: ScreenProps) {
  const line = params['lineId'] ?? '';
  const found = useRequest(
    async (signal) => {
      const { project_id: project } = await unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}', {
          params: { path: { line_id: line } },
          signal,
        }),
      );
      const packages = await unwrap(
        engine.GET('/api/v1/evaluation/projects/{project_id}/grader-packages', {
          params: { path: { project_id: project } },
          signal,
        }),
      );
      return { project, packages: packages.items };
    },
    [line],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Your own graders"
        trail={<Link to={`/evaluation?line=${line}`}>Test sets</Link>}
      >
        When no grader of the app knows your rule, write one in Python. It then works in runs, in
        comparisons and in the rules for a release, like the others.
      </PageHeader>
      <Load state={found} loadingLabel="Loading your graders">
        {({ project, packages }) => (
          <>
            <AddPackage project={project} onAdded={found.reload} />
            <Packages line={line} rows={packages} onRemoved={found.reload} />
          </>
        )}
      </Load>
    </div>
  );
}

function AddPackage({ project, onAdded }: { project: string; onAdded: () => void }) {
  const [busy, setBusy] = useState(false);
  const [added, setAdded] = useState<Package | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function add([file]: File[]) {
    if (!file) return;
    setBusy(true);
    setAdded(null);
    setProblem(null);
    try {
      const { content_base64 } = await toCaseFile(file);
      const made = await unwrap(
        engine.POST('/api/v1/evaluation/projects/{project_id}/grader-packages', {
          params: { path: { project_id: project } },
          body: { content_base64 },
        }),
      );
      setAdded(made);
      onAdded();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  async function saveSample() {
    setProblem(null);
    try {
      const sample = await unwrap(
        engine.GET('/api/v1/evaluation/grader-packages/sample', { parseAs: 'blob' }),
      );
      await saveFile('sample-grader.zip', sample as Blob);
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <Card
      title="Add a grader"
      actions={
        <Button icon="download" onClick={() => void saveSample()}>
          Save a sample package
        </Button>
      }
    >
      <p>
        A package is a ZIP file with a short description, a Python function and examples of right
        and wrong answers. Start with the sample and change it. The app runs the examples first, and
        takes the package only when every one has the result that it says. The function runs closed
        off, without network and without your files.
      </p>
      <FileDrop
        label="Package of a grader"
        accept={['.zip']}
        maxBytes={MAX_PACKAGE}
        multiple={false}
        blockedReason={busy ? 'The examples of the package are running.' : null}
        onFiles={(files) => void add(files)}
      >
        <p className="nx-hint">
          For a change, give the package a new version. Old results stay with the old one.
        </p>
      </FileDrop>
      <div aria-live="polite">
        {busy && <p>The examples are running…</p>}
        {added && (
          <Notice tone="good" title={`${added.title} ${added.version} was added.`}>
            {added.examples === 1
              ? 'Its example has the right result.'
              : `All ${added.examples} examples have the right result.`}{' '}
            Choose it under “Graders” in a test set.
          </Notice>
        )}
      </div>
      {problem && <ErrorState problem={problem} compact />}
    </Card>
  );
}

function Packages(props: { line: string; rows: readonly Package[]; onRemoved: () => void }) {
  const { line, rows, onRemoved } = props;
  const [removing, setRemoving] = useState<Package | null>(null);
  if (rows.length === 0) return <p className="nx-hint">This project has no graders of its own.</p>;
  const columns: ReadonlyArray<Column<Package>> = [
    {
      id: 'title',
      header: 'Grader',
      minWidth: 18,
      grow: 3,
      cell: (row) => (
        <span dir="auto">
          {row.title}
          {row.description && <div className="nx-hint">{row.description}</div>}
        </span>
      ),
      sortValue: (row) => row.title,
    },
    {
      id: 'version',
      header: 'Version',
      minWidth: 9,
      cell: (row) => (
        <>
          {row.version}{' '}
          {row.newest ? (
            <StatusLabel tone="good">Newest</StatusLabel>
          ) : (
            <StatusLabel tone="quiet">Older</StatusLabel>
          )}
        </>
      ),
    },
    { id: 'added', header: 'Added', minWidth: 10, cell: (row) => formatDateTime(row.created_at) },
    {
      id: 'used',
      header: 'Test sets with it',
      minWidth: 12,
      grow: 2,
      cell: (row) => <span dir="auto">{row.used_by.join(', ') || 'None'}</span>,
    },
    {
      id: 'actions',
      header: 'Actions',
      minWidth: 12,
      grow: 0,
      cell: (row) => (
        <div className="nx-row">
          <Link to={`/evaluation/graders?line=${line}&kind=package:${row.id}`}>Try it</Link>
          <Button
            size="small"
            icon="trash"
            blockedReason={
              row.used_by.length > 0
                ? `${plural(row.used_by.length, 'test set uses', 'test sets use')} it, and old results have to stay readable.`
                : null
            }
            onClick={() => setRemoving(row)}
          >
            Remove
          </Button>
        </div>
      ),
    },
  ];
  return (
    <>
      <DataTable
        label="Your own graders"
        layout="fit"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
      />
      <ConfirmDialog
        open={removing !== null}
        title={`Remove ${removing?.title} ${removing?.version}?`}
        confirmLabel="Remove it"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          await unwrap(
            engine.DELETE('/api/v1/evaluation/grader-packages/{package_id}', {
              params: { path: { package_id: removing?.id ?? '' } },
            }),
          );
          onRemoved();
        }}
      >
        <p>No test set uses this version. You can add the same package again later.</p>
      </ConfirmDialog>
    </>
  );
}
