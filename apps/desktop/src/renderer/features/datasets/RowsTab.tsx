/** The table of rows, with filters, the panel for one row, and a form to add one. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  CheckboxField,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  Form,
  Notice,
  plural,
  SearchField,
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
import { useEffect, useState } from 'react';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { page, type Row, type Side, useAction, type VersionDetails } from './api';
import {
  answer,
  CHECK,
  CheckLabel,
  FLAG,
  LEFT_OUT,
  origin,
  question,
  REVIEW,
  ReviewLabel,
  SIDE,
  SIDES,
} from './labels';
import { RowPanel } from './RowPanel';

const columns: ReadonlyArray<Column<Row>> = [
  {
    id: 'question',
    header: 'Question',
    cell: (row) => <span dir="auto">{question(row)}</span>,
    minWidth: 14,
    grow: 3,
  },
  {
    id: 'answer',
    header: 'Answer',
    cell: (row) => <span dir="auto">{answer(row)}</span>,
    minWidth: 14,
    grow: 3,
  },
  { id: 'side', header: 'Side', cell: (row) => SIDE[row.split], minWidth: 6 },
  { id: 'category', header: 'Category', cell: (row) => row.category ?? 'none', minWidth: 7 },
  {
    id: 'state',
    header: 'State',
    cell: (row) =>
      row.left_out ? (
        <StatusLabel tone="warn" icon="stateOff">
          {LEFT_OUT[row.left_out].state}
        </StatusLabel>
      ) : row.review === 'unreviewed' ? (
        <CheckLabel check={row.check} />
      ) : (
        <ReviewLabel review={row.review} />
      ),
    minWidth: 11,
  },
  {
    id: 'origin',
    header: 'Written by',
    cell: (row) => (row.synthetic ? `Made up by ${origin(row)}` : origin(row)),
    minWidth: 9,
  },
  {
    id: 'source',
    header: 'Document',
    cell: (row) =>
      row.flag ? (
        <>
          {row.source} <StatusLabel tone="warn">{FLAG[row.flag]}</StatusLabel>
        </>
      ) : (
        (row.source ?? 'none')
      ),
    minWidth: 9,
  },
];

const SHOWN = {
  all: 'All rows',
  synthetic: 'Only made-up rows',
  not_in_documents: 'Only questions without an answer',
  refusal: 'Only refusals',
  left_out: 'Only rows left out',
  flagged: 'Only rows whose document changed',
} as const;
type Shown = keyof typeof SHOWN;

/** `value` after it has not changed for a moment, so that a search does not run for each letter. */
function useSettled(value: string): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), 250);
    return () => clearTimeout(timer);
  }, [value]);
  return settled;
}

function AddRow(props: { versionId: string; onSaved: () => void; onCancel: () => void }) {
  const form = useForm<{
    question: string;
    answer: string;
    pair: boolean;
    worse: string;
    reason: string;
    harmful: boolean;
    category: string;
    side: Side;
  }>({
    initial: {
      question: '',
      answer: '',
      pair: false,
      worse: '',
      reason: '',
      harmful: false,
      category: '',
      side: 'train',
    },
    validate: (values) => ({
      question: values.question.trim() ? null : 'Enter a question.',
      answer: values.answer.trim() ? null : 'Enter the answer that the model should give.',
      worse: !values.pair || values.worse.trim() ? null : 'Enter the worse answer.',
      reason: !values.pair || values.reason.trim() ? null : 'Say why the better answer is better.',
    }),
    onSubmit: async (values) => {
      const question = { role: 'user', content: values.question.trim(), learn: true };
      const answer = { role: 'assistant', content: values.answer.trim(), learn: true };
      await unwrap(
        engine.POST('/api/v1/datasets/versions/{version_id}/rows', {
          params: { path: { version_id: props.versionId } },
          body: {
            ...(values.pair
              ? {
                  messages: [question],
                  chosen: [answer],
                  rejected: [{ ...answer, content: values.worse.trim() }],
                  reason: values.reason.trim(),
                }
              : { messages: [question, answer] }),
            harmful: values.pair && values.harmful,
            category: values.category.trim() || null,
            split: values.side,
          },
        }),
      );
      props.onSaved();
    },
  });
  const { pair } = form.values;
  return (
    <Form form={form} submitLabel="Add row" onCancel={props.onCancel}>
      <TextAreaField label="Question" {...form.field('question')} />
      <TextAreaField label={pair ? 'Better answer' : 'Answer'} {...form.field('answer')} />
      <CheckboxField
        label="Add a worse answer too, for preference tuning"
        checked={pair}
        onChange={(on) => form.set('pair', on)}
      />
      {pair && (
        <>
          <TextAreaField label="Worse answer" {...form.field('worse')} />
          <TextField
            label="Why is the better answer better?"
            maxLength={5000}
            {...form.field('reason')}
          />
          <CheckboxField
            label="The worse answer has harmful content"
            checked={form.values.harmful}
            onChange={(on) => form.set('harmful', on)}
          />
        </>
      )}
      <TextField label="Category" optional maxLength={200} {...form.field('category')} />
      <SelectField
        label="Side"
        hint="When the draft is split by document, the split decides instead."
        options={SIDES.map((side) => ({ value: side, label: SIDE[side] }))}
        {...form.field('side')}
      />
    </Form>
  );
}

export function RowsTab(props: {
  details: VersionDetails;
  /** Start with the rows that the support check left out. */
  onlyRejected?: boolean;
  /** The row whose panel is open at the start. */
  firstOpen?: string | null;
  onChanged: () => void;
}) {
  const { onlyRejected = false } = props;
  const { version } = props.details;
  const draft = version.state === 'draft';
  const [search, setSearch] = useState('');
  const [side, setSide] = useState<Side | 'all'>('all');
  const [category, setCategory] = useState('');
  const [check, setCheck] = useState<Row['check'] | 'all'>(onlyRejected ? 'failed' : 'all');
  const [review, setReview] = useState<Row['review'] | 'all'>('all');
  const [kind, setKind] = useState<Shown>(onlyRejected ? 'left_out' : 'all');
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [open, setOpen] = useState<string | null>(props.firstOpen ?? null);
  const [adding, setAdding] = useState(false);
  const [changes, setChanges] = useState(0);
  const action = useAction();
  const text = useSettled(search.trim());
  const filtered =
    text !== '' ||
    category !== '' ||
    [side, check, review, kind].some((filter) => filter !== 'all');

  const rows = useCursorRows<Row>(
    ({ cursor, limit, signal }) =>
      page(
        engine.GET('/api/v1/datasets/versions/{version_id}/rows', {
          params: {
            path: { version_id: version.id },
            query: {
              cursor,
              limit,
              split: side === 'all' ? null : side,
              category: category || null,
              check: check === 'all' ? null : check,
              review: review === 'all' ? null : review,
              synthetic: kind === 'synthetic' ? true : null,
              purpose: kind === 'not_in_documents' || kind === 'refusal' ? kind : null,
              left_out: kind === 'left_out' ? true : null,
              flagged: kind === 'flagged',
              text: text || null,
            },
          },
          signal,
        }),
      ),
    [version.id, side, category, check, review, kind, text, changes],
  );
  const flagged = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/documents/changed', {
          params: { path: { version_id: version.id } },
          signal,
        }),
      ),
    [version.id, changes],
  );
  useLiveReload(['sources.document'], () => setChanges((old) => old + 1));
  const flaggedRows = flagged.status === 'ready' ? flagged.data.row_count : 0;
  const changed = () => {
    setChanges((old) => old + 1);
    props.onChanged();
  };

  async function leaveOut() {
    const count = selected.size;
    const done = await action.run(() =>
      unwrap(
        engine.POST('/api/v1/datasets/versions/{version_id}/rows/leave-out', {
          params: { path: { version_id: version.id } },
          body: { row_ids: [...selected] },
        }),
      ),
    );
    if (!done) return;
    setSelected(new Set());
    announce(`${plural(count, 'row', 'rows')} left out.`);
    changed();
  }

  const add = draft && (
    <Button icon="add" onClick={() => setAdding(true)}>
      Add row
    </Button>
  );
  return (
    <div className="nx-stack">
      <Toolbar label="Filters">
        <SearchField
          label="Search rows"
          placeholder="Search rows"
          value={search}
          onChange={setSearch}
        />
        <SelectField
          label="Side"
          value={side}
          onChange={setSide}
          options={[
            { value: 'all', label: 'All sides' },
            ...SIDES.map((it) => ({ value: it, label: SIDE[it] })),
          ]}
        />
        <SelectField
          label="Category"
          value={category || 'all'}
          onChange={(value) => setCategory(value === 'all' ? '' : value)}
          options={[
            { value: 'all', label: 'All categories' },
            ...Object.keys(version.rows_by_category).map((it) => ({ value: it, label: it })),
          ]}
        />
        <SelectField
          label="Support check"
          value={check}
          onChange={setCheck}
          options={[
            { value: 'all', label: 'All results' },
            ...(Object.keys(CHECK) as Array<Row['check']>).map((it) => ({
              value: it,
              label: CHECK[it],
            })),
          ]}
        />
        <SelectField
          label="Review"
          value={review}
          onChange={setReview}
          options={[
            { value: 'all', label: 'All reviews' },
            ...(Object.keys(REVIEW) as Array<Row['review']>).map((it) => ({
              value: it,
              label: REVIEW[it],
            })),
          ]}
        />
        <SelectField
          label="Show"
          value={kind}
          onChange={setKind}
          options={(Object.keys(SHOWN) as Shown[]).map((it) => ({ value: it, label: SHOWN[it] }))}
        />
        {add}
      </Toolbar>
      {action.problem && <ErrorState problem={action.problem} compact />}
      {flaggedRows > 0 && kind !== 'flagged' && (
        <Notice
          tone="warn"
          title={`${plural(flaggedRows, 'row comes', 'rows come')} from documents that have changed`}
          action={
            <Button size="small" onClick={() => setKind('flagged')}>
              Show these rows
            </Button>
          }
        >
          The documents were deleted, excluded or changed since. The rows stay until you decide.
        </Notice>
      )}
      <DataTable
        label="Rows"
        columns={columns}
        rows={rows}
        rowId={(row) => row.row_id}
        onOpenRow={(row) => setOpen(row.row_id)}
        {...(draft && {
          selected,
          onSelectedChange: setSelected,
          selectionActions: (
            <Button size="small" busy={action.busy} onClick={() => void leaveOut()}>
              Leave out
            </Button>
          ),
        })}
        whenEmpty={
          filtered ? (
            <EmptyState title="No row matches the filters" />
          ) : (
            <EmptyState title="No rows yet" action={add}>
              Rows come from your documents, from a file, or from your keyboard.
            </EmptyState>
          )
        }
      />
      <SidePanel open={open !== null} title="Row" onClose={() => setOpen(null)}>
        {open && <RowPanel versionId={version.id} rowId={open} draft={draft} onChanged={changed} />}
      </SidePanel>
      <Dialog open={adding} title="Add a row" onClose={() => setAdding(false)}>
        <AddRow
          versionId={version.id}
          onCancel={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            changed();
          }}
        />
      </Dialog>
    </div>
  );
}
