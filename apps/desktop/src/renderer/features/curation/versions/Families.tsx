import { unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  SelectField,
  SidePanel,
  Toolbar,
  useCursorRows,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { asPage } from '../requests';
import { FamilyDetails } from './FamilyDetails';
import type { Family } from './words';

type Show = 'open' | 'retired' | 'all';

/** Documents that are versions of each other. Open a row to see the evidence and to decide. */
export function Families(props: { projectId: string; first: Show; onChanged: () => void }) {
  const { projectId, first, onChanged } = props;
  const [show, setShow] = useState<Show>(first);
  const [open, setOpen] = useState<Family | null>(null);
  const rows = useCursorRows<Family>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/curation/versions/families', {
            params: {
              query: { project_id: projectId, show, limit, ...(cursor ? { cursor } : {}) },
            },
            signal,
          }),
        ),
      ),
    [projectId, show],
    50,
  );

  const columns: Array<Column<Family>> = [
    { id: 'title', header: 'Newest version', cell: (row) => row.title, minWidth: 14, grow: 4 },
    {
      id: 'versions',
      header: 'Versions',
      cell: (row) => formatNumber(row.documents.length),
      align: 'end',
      minWidth: 6.5,
    },
    {
      id: 'confirm',
      header: 'To confirm',
      cell: (row) => formatNumber(row.to_confirm),
      align: 'end',
      minWidth: 6.5,
    },
    {
      id: 'answer',
      header: 'Questions',
      cell: (row) => formatNumber(row.to_answer),
      align: 'end',
      minWidth: 6.5,
    },
    {
      id: 'retired',
      header: 'Retired',
      cell: (row) =>
        formatNumber(
          row.documents.filter((one) => one.state === 'retired' || one.state === 'retires_later')
            .length,
        ),
      align: 'end',
      minWidth: 6.5,
    },
  ];

  return (
    <Card title="Documents in several versions">
      <Toolbar label="Filters">
        <SelectField<Show>
          label="Show"
          value={show}
          onChange={setShow}
          options={[
            { value: 'open', label: 'To confirm or to answer' },
            { value: 'retired', label: 'With retired documents' },
            { value: 'all', label: 'All' },
          ]}
        />
      </Toolbar>
      <DataTable
        label="Documents in several versions"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={setOpen}
        whenEmpty={
          <EmptyState
            title={show === 'open' ? 'Nothing waits for you' : 'No document has several versions'}
          >
            {show === 'all' &&
              'The app goes by the name, a date of effect and a version number. When the names differ, connect the two documents yourself.'}
          </EmptyState>
        }
      />
      <SidePanel
        open={open !== null}
        title={open?.title ?? ''}
        size="large"
        onClose={() => setOpen(null)}
      >
        {open && (
          <FamilyDetails
            key={open.id}
            projectId={projectId}
            family={open}
            onChanged={() => {
              rows.reload();
              onChanged();
            }}
          />
        )}
      </SidePanel>
    </Card>
  );
}
