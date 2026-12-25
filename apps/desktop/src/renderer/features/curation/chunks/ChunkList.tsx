import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  SelectField,
  SidePanel,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { asPage } from '../requests';
import { type Chunk, ChunkFlags, ChunkText, headingText, pagesText } from './words';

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
export function ChunkList({ projectId }: { projectId: string }) {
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
          ]}
        />
      </Toolbar>
      <ChunkTable
        projectId={projectId}
        filter={{ ...(kind === 'all' ? {} : { kind }), ...(flag === 'all' ? {} : { flag }) }}
      />
    </Card>
  );
}

export function ChunkTable({ projectId, filter }: { projectId: string; filter: Filter }) {
  const [open, setOpen] = useState<Chunk | null>(null);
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
  return (
    <>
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
        {open && <Details key={open.id} id={open.id} />}
      </SidePanel>
    </>
  );
}

/** A chunk at its place in the document. */
function Details({ id }: { id: string }) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/chunks/items/{chunk_id}', {
          params: { path: { chunk_id: id } },
          signal,
        }),
      ),
    [id],
  );
  return (
    <Load state={state} loadingLabel="Loading the chunk">
      {({ chunk, before, after, document_path, source_name, held, out_of_date }) => (
        <div className="nx-stack">
          {out_of_date.length > 0 && (
            <Notice tone="warn" title="This chunk is not used for new rows any more.">
              {out_of_date.map((row) => row.title).join('. ')}.
            </Notice>
          )}
          {chunk.flags.length > 0 && (
            <div className="cur-put">
              <ChunkFlags chunk={chunk} />
            </div>
          )}
          <KeyValueList
            items={[
              {
                label: 'Document',
                value: document_path
                  ? `${source_name}, ${document_path}`
                  : 'Not in the workspace any more',
              },
              { label: 'Place', value: `${pagesText(chunk)}, version ${chunk.document_version}` },
              { label: 'Heading', value: headingText(chunk) },
              { label: 'Tokens', value: formatNumber(chunk.token_count) },
              {
                label: 'Redacted values',
                value:
                  Object.entries(chunk.redactions)
                    .map(([type, count]) => `${type.replaceAll('_', ' ')}: ${count}`)
                    .join(', ') || 'none',
              },
            ]}
          />
          <section>
            <h3>At its place in the document</h3>
            <p className="cur-text">
              {before && <span className="cur-around">… {before}</span>}
              <mark>
                <ChunkText chunk={chunk} />
              </mark>
              {after && <span className="cur-around">{after} …</span>}
            </p>
            {held && (
              <p className="nx-hint">
                The document is on hold because of personal data, so the text around it is not
                shown.
              </p>
            )}
          </section>
        </div>
      )}
    </Load>
  );
}
