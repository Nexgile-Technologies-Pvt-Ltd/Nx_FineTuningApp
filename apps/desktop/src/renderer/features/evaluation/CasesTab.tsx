/** The open cases of one version, with filters, and a form to add or correct one. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  KeyValueList,
  Notice,
  plural,
  SearchField,
  SelectField,
  SidePanel,
  StatusLabel,
  Toolbar,
  useCursorRows,
} from '@nexgile/ui';
import { useDeferredValue, useState } from 'react';
import { engine } from '../../app/engine';
import { CaseForm } from './CaseForm';
import { AllowedCases, AllowForm } from './AllowedCases';
import { type Case, checkFacts, type VersionInfo } from './data';
import { DeletedCases } from './DeletedCases';

const COLUMNS: ReadonlyArray<Column<Case>> = [
  { id: 'question', header: 'Question', minWidth: 20, grow: 3, cell: (row) => row.text.question },
  {
    id: 'reference',
    header: 'Right answer',
    minWidth: 14,
    grow: 2,
    cell: (row) => row.text.reference ?? 'None',
  },
  { id: 'slice', header: 'Category', minWidth: 9, cell: (row) => row.slice },
  {
    id: 'marks',
    header: 'Marks',
    minWidth: 9,
    grow: 0,
    cell: (row) => (row.critical ? <StatusLabel tone="info">Critical</StatusLabel> : null),
  },
];

const ALL = '*';

export function CasesTab({ info, onChanged }: { info: VersionInfo; onChanged: () => void }) {
  const set = info.test_set;
  const [slice, setSlice] = useState(ALL);
  const [only, setOnly] = useState<'all' | 'critical'>('all');
  const [words, setWords] = useState('');
  const text = useDeferredValue(words.trim());
  const [opened, setOpened] = useState<Case | null>(null);
  const [editing, setEditing] = useState<Case | 'new' | null>(null);
  const [allowing, setAllowing] = useState<Case | null>(null);
  const [hidden, setHidden] = useState(0);
  const [deleted, setDeleted] = useState(0);
  const latest = info.in_use;

  const rows = useCursorRows<Case>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/cases', {
          params: {
            path: { test_set_id: set.id },
            query: {
              version: set.version,
              limit,
              ...(cursor ? { cursor } : {}),
              ...(slice === ALL ? {} : { slice }),
              ...(only === 'critical' ? { critical: true } : {}),
              ...(text ? { text } : {}),
            },
          },
          signal,
        }),
      );
      setHidden(page.hidden_blind_cases);
      setDeleted(page.deleted_cases);
      return { items: page.items, nextCursor: page.next_cursor };
    },
    [set.id, set.version, slice, only, text],
  );
  const small = set.slices.filter((entry) => entry.warning);

  return (
    <div className="nx-stack">
      {hidden > 0 && (
        <Notice tone="info">
          {plural(hidden, 'blind case is', 'blind cases are')} not shown here, and a search does not
          look at them.
        </Notice>
      )}
      <DeletedCases count={deleted}>
        So this version cannot be used again. Its results stay as they were.
      </DeletedCases>
      {small.length > 0 && (
        <Notice
          tone="warn"
          title={`${plural(small.length, 'category has', 'categories have')} few cases`}
        >
          <ul>
            {small.map((entry) => (
              <li key={entry.name}>
                <span dir="auto">{entry.name}</span>: {entry.warning}
              </li>
            ))}
          </ul>
        </Notice>
      )}
      <Toolbar label="Filters">
        <SearchField
          label="Search the open cases"
          placeholder="Search"
          value={words}
          onChange={setWords}
        />
        <SelectField
          label="Category"
          hideLabel
          value={slice}
          onChange={setSlice}
          options={[
            { value: ALL, label: 'All categories' },
            ...set.slices.map((entry) => ({
              value: entry.name,
              label: `${entry.name} (${entry.cases})`,
            })),
          ]}
        />
        <SelectField
          label="Marks"
          hideLabel
          value={only}
          onChange={setOnly}
          options={[
            { value: 'all', label: 'All cases' },
            { value: 'critical', label: 'Critical cases only' },
          ]}
        />
        <Button
          icon="add"
          blockedReason={latest ? null : 'Go to the version in use to add a case.'}
          onClick={() => setEditing('new')}
        >
          Add a case
        </Button>
      </Toolbar>
      <DataTable
        label="Test cases"
        columns={COLUMNS}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={setOpened}
        whenEmpty={
          <EmptyState title="No open case fits">Change the filters, or add a case.</EmptyState>
        }
      />
      <SidePanel
        open={opened !== null}
        title="Test case"
        onClose={() => setOpened(null)}
        footer={
          <>
            {set.kind === 'safety' && (
              <Button
                blockedReason={latest ? null : 'Go to the version in use to allow a case.'}
                onClick={() => {
                  setAllowing(opened);
                  setOpened(null);
                }}
              >
                Allow it in our field
              </Button>
            )}
            <Button
              icon="edit"
              blockedReason={latest ? null : 'Go to the version in use to correct a case.'}
              onClick={() => {
                setEditing(opened);
                setOpened(null);
              }}
            >
              Change this case
            </Button>
          </>
        }
      >
        {opened && <CaseDetails item={opened} />}
      </SidePanel>
      <Dialog
        open={editing !== null}
        size="large"
        title={editing === 'new' ? 'Add a case' : 'Change this case'}
        onClose={() => setEditing(null)}
      >
        {editing !== null && (
          <CaseForm
            info={info}
            item={editing === 'new' ? null : editing}
            onCancel={() => setEditing(null)}
            onSaved={() => {
              setEditing(null);
              onChanged();
            }}
          />
        )}
      </Dialog>
      {set.kind === 'safety' && <AllowedCases testSetId={set.id} version={set.version} />}
      <Dialog
        open={allowing !== null}
        title="Allow this case in your field?"
        onClose={() => setAllowing(null)}
      >
        {allowing && (
          <AllowForm
            info={info}
            item={allowing}
            onCancel={() => setAllowing(null)}
            onSaved={() => {
              setAllowing(null);
              onChanged();
            }}
          />
        )}
      </Dialog>
    </div>
  );
}

function CaseDetails({ item }: { item: Case }) {
  const { text } = item;
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Question', value: text.question },
          { label: 'Right answer', value: text.reference ?? 'None' },
          ...checkFacts(item),
          { label: 'Category', value: item.slice },
          { label: 'Importance', value: item.importance },
          { label: 'Critical', value: item.critical ? 'Yes, it must never fail' : 'No' },
          { label: 'Note', value: text.note ?? 'None' },
        ]}
      />
      {(text.history ?? []).length > 0 && (
        <section aria-label="Earlier turns">
          <h3>Earlier turns</h3>
          {(text.history ?? []).map((turn, index) => (
            <p key={index} dir="auto">
              <strong>{turn.role}:</strong> {turn.content}
            </p>
          ))}
        </section>
      )}
      {(text.passages ?? []).map((passage) => (
        <section key={`${passage.document_name}-${passage.text}`} aria-label="Source passage">
          <h3 dir="auto">
            {passage.document_name || 'Source passage'}
            {passage.page ? `, page ${passage.page}` : ''}
          </h3>
          <blockquote dir="auto">{passage.text || 'The passage is not stored.'}</blockquote>
        </section>
      ))}
    </div>
  );
}
