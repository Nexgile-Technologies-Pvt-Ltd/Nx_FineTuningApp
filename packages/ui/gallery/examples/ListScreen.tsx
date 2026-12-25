/**
 * COPY THIS FILE to start a list screen. It has everything a list needs:
 * filters, paging, selection, a panel with the details, a form to add an item,
 * and the loading, empty and error states.
 *
 * Replace `fetchQuestions` and `addQuestion` with calls to your module, and
 * replace the columns. In your own feature the import is from '@nexgile/ui'.
 */
import { useState } from 'react';

import {
  Button,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  formatNumber,
  KeyValueList,
  PageHeader,
  SampleDataNotice,
  SearchField,
  SelectField,
  SidePanel,
  StatusLabel,
  TextAreaField,
  Toolbar,
  useCursorRows,
  useForm,
  type Column,
  type Page,
} from '../../src';
import { sampleRow, wait, type SampleRow } from '../data';

type StateFilter = 'all' | SampleRow['state'];

// 1. The requests. They stand in for GET and POST /api/v1/<module>/...
const TOTAL = 5000;
const extra: SampleRow[] = [];

async function fetchQuestions(request: {
  search: string;
  state: StateFilter;
  cursor: string | null;
  limit: number;
  signal: AbortSignal;
}): Promise<Page<SampleRow>> {
  await wait(250, request.signal);
  const all = [...extra, ...Array.from({ length: TOTAL }, (_, index) => sampleRow(index))].filter(
    (row) =>
      (request.state === 'all' || row.state === request.state) &&
      row.question.toLowerCase().includes(request.search.toLowerCase()),
  );
  const start = Number(request.cursor ?? 0);
  const end = start + request.limit;
  return {
    items: all.slice(start, end),
    nextCursor: end < all.length ? String(end) : null,
    total: all.length,
  };
}

async function addQuestion(question: string): Promise<void> {
  await wait(400);
  extra.unshift({
    ...sampleRow(extra.length),
    id: `added-${extra.length}`,
    question,
    state: 'waiting',
  });
}

// 2. The columns.
const STATE_LABEL = {
  approved: <StatusLabel tone="good">Approved</StatusLabel>,
  waiting: (
    <StatusLabel tone="warn" icon="stateWaiting">
      Waiting for review
    </StatusLabel>
  ),
  rejected: <StatusLabel tone="bad">Rejected</StatusLabel>,
};

const columns: Array<Column<SampleRow>> = [
  { id: 'question', header: 'Question', cell: (row) => row.question, minWidth: 16, grow: 3 },
  { id: 'category', header: 'Category', cell: (row) => row.category },
  { id: 'state', header: 'State', cell: (row) => STATE_LABEL[row.state], minWidth: 12 },
  {
    id: 'tokens',
    header: 'Tokens',
    cell: (row) => formatNumber(row.tokens),
    align: 'end',
    minWidth: 6,
  },
];

// 3. The form. It checks the fields, and the dialog asks before it drops changes.
function AddQuestion(props: { onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { question: '' },
    validate: (values) => ({ question: values.question.trim() ? null : 'Enter a question.' }),
    onSubmit: async (values) => {
      await addQuestion(values.question.trim());
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Add question" onCancel={props.onCancel}>
      <TextAreaField label="Question" hint="As a user would ask it." {...form.field('question')} />
    </Form>
  );
}

// 4. The screen.
export function ListScreen() {
  const [search, setSearch] = useState('');
  const [state, setState] = useState<StateFilter>('all');
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [open, setOpen] = useState<SampleRow | null>(null);
  const [adding, setAdding] = useState(false);
  const [version, setVersion] = useState(0);
  const rows = useCursorRows<SampleRow>(
    (page) => fetchQuestions({ ...page, search, state }),
    [search, state, version],
  );
  const add = (
    <Button variant="primary" icon="add" onClick={() => setAdding(true)}>
      Add question
    </Button>
  );

  return (
    <div className="nx-stack">
      <PageHeader title="Questions" actions={add}>
        The questions that the model learns from.
      </PageHeader>
      <SampleDataNotice />
      <Toolbar label="Filters">
        <SearchField
          label="Search questions"
          placeholder="Search questions"
          value={search}
          onChange={setSearch}
        />
        <SelectField<StateFilter>
          label="State"
          value={state}
          onChange={setState}
          options={[
            { value: 'all', label: 'All states' },
            { value: 'approved', label: 'Approved' },
            { value: 'waiting', label: 'Waiting for review' },
            { value: 'rejected', label: 'Rejected' },
          ]}
        />
      </Toolbar>
      <DataTable
        label="Questions"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={setOpen}
        selected={selected}
        onSelectedChange={setSelected}
        whenEmpty={
          search || state !== 'all' ? (
            <EmptyState
              title="No question matches"
              action={
                <Button
                  onClick={() => {
                    setSearch('');
                    setState('all');
                  }}
                >
                  Clear the filters
                </Button>
              }
            />
          ) : (
            <EmptyState title="No questions yet" action={add}>
              Add the first question that the model should answer.
            </EmptyState>
          )
        }
      />
      <SidePanel open={open !== null} title="Question" onClose={() => setOpen(null)} size="small">
        {open && (
          <div className="nx-stack">
            <p dir="auto">{open.question}</p>
            {STATE_LABEL[open.state]}
            <KeyValueList
              items={[
                { label: 'Category', value: open.category },
                { label: 'Tokens', value: formatNumber(open.tokens) },
                { label: 'Added', value: formatDateTime(open.added) },
              ]}
            />
          </div>
        )}
      </SidePanel>
      <Dialog open={adding} title="Add a question" onClose={() => setAdding(false)}>
        <AddQuestion
          onCancel={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            setVersion((old) => old + 1);
          }}
        />
      </Dialog>
    </div>
  );
}
