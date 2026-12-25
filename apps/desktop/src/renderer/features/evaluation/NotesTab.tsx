/** All notes about the cases of a test set: what to correct, and ideas for new examples. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  Load,
  SelectField,
  StatusLabel,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { type CaseNote, NOTE_WORDS } from './CaseNotes';

const COLUMNS: ReadonlyArray<Column<CaseNote>> = [
  {
    id: 'kind',
    header: 'Kind',
    minWidth: 13,
    grow: 0,
    cell: ({ kind }) => (
      <StatusLabel tone={NOTE_WORDS[kind].tone}>{NOTE_WORDS[kind].words}</StatusLabel>
    ),
  },
  { id: 'text', header: 'Text', minWidth: 20, grow: 4, cell: (row) => row.text },
  {
    id: 'made',
    header: 'Written',
    minWidth: 10,
    grow: 0,
    cell: (row) => formatDateTime(row.created_at),
  },
];

const ALL = '*';

export function NotesTab({ testSetId }: { testSetId: string }) {
  const navigate = useNavigate();
  const [kind, setKind] = useState<Schemas['NoteKind'] | typeof ALL>(ALL);
  const notes = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/notes', {
          params: { path: { test_set_id: testSetId }, query: kind === ALL ? {} : { kind } },
          signal,
        }),
      ),
    [testSetId, kind],
  );
  return (
    <div className="nx-stack">
      <Toolbar label="Filters">
        <SelectField
          label="Kind of note"
          hideLabel
          value={kind}
          onChange={setKind}
          options={[
            { value: ALL, label: 'All notes' },
            { value: 'wrong_case', label: 'Wrong test cases' },
            { value: 'training_idea', label: 'Ideas for new examples' },
            { value: 'note', label: 'Other notes' },
          ]}
        />
      </Toolbar>
      <Load
        state={notes}
        loadingLabel="Loading the notes"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={
          <EmptyState title="No notes yet">
            Open a case in the result of a run to write one.
          </EmptyState>
        }
      >
        {(data) => (
          <DataTable
            label="Notes"
            layout="fit"
            columns={COLUMNS}
            rows={data.items}
            rowId={(row) => row.id}
            onOpenRow={(row) => navigate(`/evaluation/runs/${row.run_id}/cases/${row.case_id}`)}
          />
        )}
      </Load>
    </div>
  );
}
