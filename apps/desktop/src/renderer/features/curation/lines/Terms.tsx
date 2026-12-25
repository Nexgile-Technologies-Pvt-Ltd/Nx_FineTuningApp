import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  Form,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  plural,
  SelectField,
  SidePanel,
  StatusLabel,
  TextAreaField,
  TextField,
  Toolbar,
  useCursorRows,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useDeferredValue, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { pathTo } from '../project';
import { asPage } from '../requests';
import { useOne } from '../useOne';
import { BASE, GAPS, type Line, type LineTerm } from './words';

type Which = 'all' | 'pairs' | 'cases' | 'not_needed';

/** The terms of the map, those with the fewest pairs and test cases first. */
export function Terms({ line, onChanged }: { line: Line; onChanged: () => void }) {
  const [which, setWhich] = useState<Which>('all');
  const [typed, setTyped] = useState('');
  const text = useDeferredValue(typed.trim());
  const [open, setOpen] = useState<LineTerm | null>(null);
  const rows = useCursorRows<LineTerm>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET(`${BASE}/terms`, {
            params: {
              path: { line_id: line.line_id },
              query: {
                limit,
                ...(cursor ? { cursor } : {}),
                ...(which === 'pairs' || which === 'cases' ? { gap: which } : {}),
                not_needed: which === 'not_needed',
                ...(text ? { contains: text } : {}),
              },
            },
            signal,
          }),
        ),
      ),
    [line.line_id, which, text],
    100,
  );
  function changed() {
    setOpen(null);
    rows.reload();
    onChanged();
  }
  const columns: Array<Column<LineTerm>> = [
    { id: 'name', header: 'Term', cell: (row) => row.name, minWidth: 12, grow: 4 },
    { id: 'pairs', header: 'Pairs', cell: (row) => formatNumber(row.pairs), minWidth: 5 },
    { id: 'cases', header: 'Test cases', cell: (row) => formatNumber(row.cases), minWidth: 6 },
    { id: 'chunks', header: 'In the documents', cell: chunksText, minWidth: 9 },
    {
      id: 'gaps',
      header: 'What is missing',
      cell: (row) =>
        row.not_needed ? (
          'Not needed'
        ) : row.gaps.length === 0 ? (
          <StatusLabel tone="good">Enough</StatusLabel>
        ) : (
          <StatusLabel tone="warn">{row.gaps.map((it) => GAPS[it]).join(', ')}</StatusLabel>
        ),
      minWidth: 13,
      grow: 2,
    },
    {
      id: 'conflicts',
      header: 'Contradictions',
      cell: (row) => (row.conflicts ? formatNumber(row.conflicts) : ''),
      minWidth: 8,
    },
  ];
  return (
    <Card title="Terms">
      <p>
        Open a term to add a test case, or to say that this model line does not need it. Terms that
        are rare in your documents and in real use can stay without pairs.
      </p>
      <Toolbar label="Filters">
        <SelectField<Which>
          label="Show"
          value={which}
          onChange={setWhich}
          options={[
            { value: 'all', label: 'All terms' },
            { value: 'pairs', label: 'Few pairs' },
            { value: 'cases', label: 'Few test cases' },
            { value: 'not_needed', label: 'Not needed' },
          ]}
        />
        <TextField label="Search the terms" value={typed} onChange={setTyped} />
      </Toolbar>
      <DataTable
        label="Terms with their pairs and test cases"
        columns={columns}
        rows={rows}
        rowId={(row) => row.term_id}
        onOpenRow={setOpen}
        whenEmpty={<EmptyState title="No term matches" />}
      />
      <SidePanel
        open={open !== null}
        title={open?.name ?? ''}
        size="large"
        onClose={() => setOpen(null)}
      >
        {open && <OneTerm key={open.term_id} line={line} term={open} onChanged={changed} />}
      </SidePanel>
    </Card>
  );
}

function chunksText({ chunks }: LineTerm): string {
  if (chunks === null) return 'Not looked yet';
  return chunks === 0 ? 'Not found' : plural(chunks, 'chunk', 'chunks');
}

function OneTerm(props: { line: Line; term: LineTerm; onChanged: () => void }) {
  const { line, term, onChanged } = props;
  const { busy, problem, run } = useOne(onChanged);
  const mark = (needed: boolean) =>
    run(
      'mark',
      () =>
        unwrap(
          engine.PUT(`${BASE}/terms/{term_id}`, {
            params: { path: { line_id: line.line_id, term_id: term.term_id } },
            body: { needed },
          }),
        ),
      needed ? 'The term is needed again.' : 'The term is marked as not needed.',
    );
  return (
    <div className="nx-stack">
      {term.definition && <p>{term.definition}</p>}
      <KeyValueList
        items={[
          { label: 'Pairs', value: formatNumber(term.pairs) },
          { label: 'Test cases', value: formatNumber(term.cases) },
          { label: 'In the documents', value: chunksText(term) },
        ]}
      />
      {term.chunk_ids.length > 0 && (
        <ul className="cur-plain" aria-label="Passages that speak of it">
          {term.chunk_ids.slice(0, 5).map((id, place) => (
            <li key={id}>
              <Link to={pathTo(`/chunks/${id}`, line.project_id)}>
                Read passage {formatNumber(place + 1)}
              </Link>
            </li>
          ))}
        </ul>
      )}
      {problem && <ErrorState problem={problem} compact />}
      <div className="cur-put">
        <Button busy={busy !== null} onClick={() => void mark(term.not_needed)}>
          {term.not_needed ? 'This line needs it' : 'Not needed for this line'}
        </Button>
      </div>
      {!term.not_needed && <AddCase line={line} term={term} onAdded={onChanged} />}
    </div>
  );
}

function AddCase(props: { line: Line; term: LineTerm; onAdded: () => void }) {
  const { line, term, onAdded } = props;
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets', {
          params: { query: { line_id: line.line_id } },
          signal,
        }),
      ),
    [line.line_id],
  );
  return (
    <section>
      <h3>Add a test case</h3>
      <Load state={state} loadingLabel="Loading the test sets">
        {({ items }) => {
          const sets = items.map((it) => it.test_set).filter((it) => it.kind === 'quality');
          return sets.length === 0 ? (
            <Notice tone="info" title="This model line has no test set yet.">
              <Link to="/evaluation">Make one in “Evaluation”</Link>
            </Notice>
          ) : (
            <CaseForm
              sets={sets.map(({ id, name }) => ({ value: id, label: name }))}
              lineId={line.line_id}
              term={term}
              onAdded={onAdded}
            />
          );
        }}
      </Load>
    </section>
  );
}

function CaseForm(props: {
  sets: Array<{ value: string; label: string }>;
  lineId: string;
  term: LineTerm;
  onAdded: () => void;
}) {
  const { sets, lineId, term, onAdded } = props;
  const form = useForm({
    initial: { set: sets[0]?.value ?? '', question: '', reference: '' },
    validate: ({ question, reference }) => ({
      question: question.trim() ? null : 'Type a question.',
      reference: reference.trim() ? null : 'Type the right answer.',
    }),
    onSubmit: async ({ set, question, reference }) => {
      await unwrap(
        engine.POST(`${BASE}/cases`, {
          params: { path: { line_id: lineId } },
          body: { term_id: term.term_id, test_set_id: set, question, reference },
        }),
      );
      announce('The test case is added. The test set has a new version.');
      onAdded();
    },
  });
  return (
    <Form form={form} submitLabel="Add the test case">
      <p>
        Results on the old test set can no longer be compared with new ones. The app also remembers
        that the map asked for this case, because that favours the map in a comparison.
      </p>
      <SelectField label="Test set" options={sets} {...form.field('set')} />
      <TextAreaField
        label="Question"
        hint={`As a user would ask it. Write “${term.name}” or another name of it.`}
        rows={3}
        {...form.field('question')}
      />
      <TextAreaField label="Right answer" rows={3} {...form.field('reference')} />
    </Form>
  );
}
