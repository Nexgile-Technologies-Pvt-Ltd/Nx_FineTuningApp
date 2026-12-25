import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  KeyValueList,
  Load,
  Notice,
  plural,
  type Problem,
  SelectField,
  SidePanel,
  toProblem,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { pathTo } from '../project';
import { asPage } from '../requests';
import {
  type Assignment,
  AssignmentState,
  assign,
  type Category,
  choiceText,
  options,
  type Overview,
} from './words';

type Filter = 'review' | 'assigned' | 'all';

/** Every document with its category, or with the reason why it waits. */
export function Assignments(props: {
  projectId: string;
  overview: Overview;
  first: Filter;
  onChanged: () => void;
}) {
  const { projectId, overview, first, onChanged } = props;
  const { categories } = overview;
  const [filter, setFilter] = useState<Filter>(first);
  const [reason, setReason] = useState('all');
  const [category, setCategory] = useState('all');
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [open, setOpen] = useState<Assignment | null>(null);

  const rows = useCursorRows<Assignment>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/curation/assignments', {
            params: {
              query: {
                project_id: projectId,
                limit,
                ...(cursor ? { cursor } : {}),
                ...(filter === 'all' ? {} : { status: filter }),
                ...(filter === 'review' && reason !== 'all'
                  ? { reason: reason as NonNullable<Assignment['review_reason']> }
                  : {}),
                ...(filter !== 'review' && category !== 'all' ? { category_id: category } : {}),
              },
            },
            signal,
          }),
        ),
      ),
    [projectId, filter, reason, category],
    100,
  );

  function changed(count: number, name: string) {
    announce(`${plural(count, 'document', 'documents')} put into ${name}.`);
    setSelected(new Set());
    rows.reload();
    onChanged();
  }

  function change<Value>(set: (value: Value) => void) {
    return (value: Value) => {
      set(value);
      setSelected(new Set()); // Nobody should assign rows that are out of sight.
    };
  }

  const columns: Array<Column<Assignment>> = [
    {
      id: 'name',
      header: 'Name',
      cell: (row) => row.document_name,
      minWidth: 14,
      grow: 3,
    },
    {
      id: 'category',
      header: 'Category',
      cell: (row) => row.category_name ?? 'none yet',
      minWidth: 10,
      grow: 2,
    },
    {
      id: 'state',
      header: 'State',
      cell: (row) => <AssignmentState row={row} />,
      minWidth: 15,
    },
    {
      id: 'first',
      header: 'Model says',
      cell: (row) => (row.model_id ? choiceText(row.first) : 'not asked'),
      minWidth: 11,
      grow: 2,
    },
    {
      id: 'second',
      header: 'Second choice',
      cell: (row) => (row.model_id ? choiceText(row.second) : 'not asked'),
      minWidth: 11,
      grow: 2,
    },
  ];

  return (
    <Card title={filter === 'review' ? 'Waiting for a person' : 'Documents'}>
      <Toolbar label="Filters">
        <SelectField<Filter>
          label="Show"
          value={filter}
          onChange={change(setFilter)}
          options={[
            { value: 'review', label: 'Waiting for a person' },
            { value: 'assigned', label: 'With a category' },
            { value: 'all', label: 'All documents' },
          ]}
        />
        {filter === 'review' ? (
          <SelectField
            label="Reason"
            value={reason}
            onChange={change(setReason)}
            options={[
              { value: 'all', label: 'All reasons' },
              ...overview.review.map((row) => ({
                value: row.reason,
                label: `${row.title} (${row.documents})`,
              })),
            ]}
          />
        ) : (
          <SelectField
            label="Category"
            value={category}
            onChange={change(setCategory)}
            options={[{ value: 'all', label: 'All categories' }, ...options(categories)]}
          />
        )}
      </Toolbar>
      <DataTable
        label="Sorted documents"
        columns={columns}
        rows={rows}
        rowId={(row) => row.document_id}
        onOpenRow={setOpen}
        selected={selected}
        onSelectedChange={setSelected}
        selectionActions={
          <PutInto
            projectId={projectId}
            categories={categories}
            documentIds={[...selected]}
            onDone={(name) => changed(selected.size, name)}
          />
        }
        whenEmpty={
          <EmptyState
            title={filter === 'review' ? 'No document is waiting' : 'No document matches'}
          />
        }
      />
      <SidePanel
        open={open !== null}
        title={open?.document_name ?? ''}
        size="large"
        onClose={() => setOpen(null)}
      >
        {open && (
          <Details
            key={open.document_id}
            projectId={projectId}
            row={open}
            categories={categories}
            onDone={(name) => {
              setOpen(null);
              changed(1, name);
            }}
          />
        )}
      </SidePanel>
    </Card>
  );
}

function PutInto(props: {
  projectId: string;
  categories: Category[];
  documentIds: string[];
  first?: string;
  onDone: (name: string) => void;
}) {
  const { projectId, categories, documentIds, first, onDone } = props;
  const [category, setCategory] = useState(first ?? categories[0]?.id ?? '');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function put() {
    setBusy(true);
    setProblem(null);
    try {
      await assign(projectId, documentIds, category);
      onDone(categories.find((row) => row.id === category)?.name ?? '');
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="cur-put">
      <SelectField
        label="Category"
        value={category}
        onChange={setCategory}
        options={options(categories)}
      />
      <Button variant="primary" busy={busy} onClick={() => void put()}>
        Put here
      </Button>
      {problem && <ErrorState problem={problem} compact />}
    </div>
  );
}

/** Why a document is where it is, and the text to check it. */
function Details(props: {
  projectId: string;
  row: Assignment;
  categories: Category[];
  onDone: (name: string) => void;
}) {
  const { projectId, row, categories, onDone } = props;
  const [problem, setProblem] = useState<Problem | null>(null);
  const evidence = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/assignments/{document_id}', {
          params: { path: { document_id: row.document_id } },
          signal,
        }),
      ),
    [row.document_id],
  );

  async function takeBack() {
    setProblem(null);
    try {
      await assign(projectId, [row.document_id], null);
      onDone('the place that it had before');
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <div className="nx-stack">
      <div>
        <AssignmentState row={row} />
      </div>
      <KeyValueList
        items={[
          { label: 'Category', value: row.category_name ?? 'none yet' },
          { label: 'Folder', value: row.folder || 'none' },
          ...(row.model_id
            ? [
                {
                  label: 'First choice of the model',
                  value: choiceText(row.first),
                },
                { label: 'Second choice', value: choiceText(row.second) },
                { label: 'Its reason', value: row.reason ?? 'none' },
              ]
            : []),
        ]}
      />
      <PutInto
        projectId={projectId}
        categories={categories}
        documentIds={[row.document_id]}
        {...((row.category_id ?? row.first?.category_id)
          ? { first: row.category_id ?? row.first?.category_id ?? '' }
          : {})}
        onDone={onDone}
      />
      {row.decided_by === 'hand' && (
        <div>
          <Button onClick={() => void takeBack()}>Take the decision by hand back</Button>
        </div>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {row.model_id && (
        <Load state={evidence} loadingLabel="Loading the passage">
          {(details) => (
            <section>
              <h3>The passage that decided it</h3>
              <p className="cur-text">{details.evidence ?? 'The model named no passage.'}</p>
            </section>
          )}
        </Load>
      )}
      {row.review_reason === 'on_hold' ? (
        <Notice
          tone="info"
          title="Nobody sees its text before a person has decided about the personal data in it."
          action={
            <Link to={pathTo(`/privacy/documents/${row.document_id}`, projectId)}>
              Look at the document
            </Link>
          }
        />
      ) : (
        <Preview documentId={row.document_id} />
      )}
    </div>
  );
}

/** The redacted beginning of a document. */
export function Preview({ documentId }: { documentId: string }) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/documents/{document_id}/preview', {
          params: { path: { document_id: documentId } },
          signal,
        }),
      ),
    [documentId],
  );
  return (
    <section>
      <h3>{state.status === 'ready' && !state.data.is_whole ? 'Its beginning' : 'Its text'}</h3>
      <Load state={state} loadingLabel="Loading the text">
        {(preview) => (
          <p className="cur-text">{preview.text || 'There is no text in this document.'}</p>
        )}
      </Load>
    </section>
  );
}
