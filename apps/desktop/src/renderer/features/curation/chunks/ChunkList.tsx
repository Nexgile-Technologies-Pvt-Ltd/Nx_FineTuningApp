import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  Notice,
  SelectField,
  SidePanel,
  Toolbar,
  useCursorRows,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { asPage } from '../requests';
import { OneChunk } from './OneChunk';
import { type Chunk, headingText, pagesText } from './words';

type Flag = Schemas['ChunkFlag'];
type Kind = Schemas['ChunkKind'];

interface Filter {
  chunk_set_id?: string;
  kind?: Kind;
  flag?: Flag;
  first_size?: number;
  last_size?: number;
}

const KINDS: Record<Kind, string> = { text: 'Text', table: 'Table', list: 'List' };

/** The chunks that datasets can use now. */
export function ChunkList(props: { projectId: string; onChanged: () => void }) {
  const { projectId, onChanged } = props;
  const [kind, setKind] = useState<Kind | 'all'>('all');
  const [flag, setFlag] = useState<Flag | 'all'>('all');
  return (
    <Card title="Chunks in use">
      <Toolbar label="Filters">
        <SelectField<Kind | 'all'>
          label="Kind"
          value={kind}
          onChange={setKind}
          options={[
            { value: 'all', label: 'All kinds' },
            { value: 'text', label: 'Text' },
            { value: 'table', label: 'Tables' },
            { value: 'list', label: 'Lists' },
          ]}
        />
        <SelectField<Flag | 'all'>
          label="Notes"
          value={flag}
          onChange={setFlag}
          options={[
            { value: 'all', label: 'With and without notes' },
            { value: 'redaction_harms_text', label: 'Says little after the redaction' },
            { value: 'personal_data_not_checked', label: 'Personal data not checked' },
            { value: 'no_headings', label: 'No headings' },
            { value: 'edited_by_hand', label: 'Changed by hand' },
            { value: 'contains_added_text', label: 'Contains added text' },
          ]}
        />
      </Toolbar>
      <ChunkTable
        projectId={projectId}
        onChanged={onChanged}
        filter={{ ...(kind === 'all' ? {} : { kind }), ...(flag === 'all' ? {} : { flag }) }}
      />
    </Card>
  );
}

export function ChunkTable(props: {
  projectId: string;
  filter: Filter;
  /** Without it, the chunks can only be read. */
  onChanged?: () => void;
}) {
  const { projectId, filter, onChanged } = props;
  const [open, setOpen] = useState<Chunk | null>(null);
  const [dropped, setDropped] = useState(false);
  const rows = useCursorRows<Chunk>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/curation/chunks/items', {
            params: {
              query: { project_id: projectId, limit, ...(cursor ? { cursor } : {}), ...filter },
            },
            signal,
          }),
        ),
      ),
    [projectId, JSON.stringify(filter)],
    100,
  );
  const columns: Array<Column<Chunk>> = [
    {
      id: 'document',
      header: 'Document',
      cell: (row) => row.document_name,
      minWidth: 12,
      grow: 3,
    },
    { id: 'heading', header: 'Heading', cell: headingText, minWidth: 12, grow: 3 },
    { id: 'place', header: 'Place', cell: pagesText, minWidth: 8 },
    {
      id: 'tokens',
      header: 'Tokens',
      cell: (row) => formatNumber(row.token_count),
      align: 'end',
      minWidth: 6,
    },
    { id: 'kind', header: 'Kind', cell: (row) => KINDS[row.kind], minWidth: 5 },
    {
      id: 'category',
      header: 'Category',
      cell: (row) => row.category_name ?? 'none',
      minWidth: 8,
      grow: 2,
    },
  ];
  function changed(next: Chunk | null) {
    setOpen(next);
    setDropped(next === null);
    rows.reload();
    onChanged?.();
  }

  return (
    <>
      {dropped && (
        <Notice tone="good" title="The chunk is not used any more.">
          You can take that back under “Changes by hand”.
        </Notice>
      )}
      <DataTable
        label="Chunks"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={setOpen}
        whenEmpty={<EmptyState title="No chunk matches" />}
      />
      <SidePanel
        open={open !== null}
        title={open ? `Chunk ${formatNumber(open.ordinal + 1)} of ${open.document_name}` : ''}
        size="large"
        onClose={() => setOpen(null)}
      >
        {open && (
          <OneChunk
            key={open.id}
            id={open.id}
            projectId={projectId}
            onChanged={onChanged && changed}
            onOpen={setOpen}
          />
        )}
      </SidePanel>
    </>
  );
}
