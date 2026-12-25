import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  formatBytes,
  formatDateTime,
  KeyValueList,
  Notice,
  PageHeader,
  SearchField,
  SelectField,
  SidePanel,
  StatusLabel,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useDeferredValue, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { NoProject, projectOf } from './project';
import { CompareReaders } from './CompareReaders';
import { asPage, loadSources } from './requests';
import { WhoMaySee } from './WhoMaySee';
import { DOCUMENT_STATES, DocumentStateLabel, MEDIA_TYPES, mediaTypeWords } from './words';

type Document = Schemas['Document'];
type StateFilter = 'present' | 'unknown_access' | Schemas['DocumentState'];

/** Without this choice, documents that are gone from their source would fill the list. */
const PRESENT = (Object.keys(DOCUMENT_STATES) as Array<Schemas['DocumentState']>).filter(
  (state) => state !== 'deleted',
);

const columns: Array<Column<Document>> = [
  {
    id: 'name',
    header: 'Name',
    cell: (row) => <span title={row.path}>{row.name}</span>,
    minWidth: 14,
    grow: 3,
  },
  { id: 'folder', header: 'Folder', cell: (row) => row.folder || 'Top folder', grow: 2 },
  { id: 'source', header: 'Source', cell: (row) => row.source_name },
  {
    id: 'state',
    header: 'State',
    cell: (row) => <DocumentStateLabel state={row.state} />,
    minWidth: 11,
  },
  {
    id: 'access',
    header: 'Who may see it',
    cell: (row) =>
      row.digest === null ? null : row.is_access_known ? (
        'Known'
      ) : (
        <StatusLabel tone="warn">Not known</StatusLabel>
      ),
    minWidth: 8,
  },
  { id: 'type', header: 'Type', cell: (row) => mediaTypeWords(row.media_type) },
  {
    id: 'size',
    header: 'Size',
    cell: (row) => formatBytes(row.size_bytes),
    align: 'end',
    minWidth: 6,
  },
];

export function DocumentsScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  if (!projectId) return <NoProject />;
  return <Documents projectId={projectId} firstSource={props.query.get('source') ?? 'all'} />;
}

function Documents({ projectId, firstSource }: { projectId: string; firstSource: string }) {
  const [search, setSearch] = useState('');
  const [state, setState] = useState<StateFilter>('present');
  const [mediaType, setMediaType] = useState('all');
  const [sourceId, setSourceId] = useState(firstSource);
  const [open, setOpen] = useState<Document | null>(null);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const wanted = useDeferredValue(search.trim());
  const sources = useRequest((signal) => loadSources(projectId, signal), [projectId]);
  const rows = useCursorRows<Document>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/sources/documents', {
            params: {
              query: {
                project_id: projectId,
                limit,
                state: state === 'present' || state === 'unknown_access' ? PRESENT : [state],
                ...(state === 'unknown_access' ? { is_access_known: false } : {}),
                ...(cursor ? { cursor } : {}),
                ...(wanted ? { name_contains: wanted } : {}),
                ...(sourceId === 'all' ? {} : { source_id: [sourceId] }),
                ...(mediaType === 'all' ? {} : { media_type: [mediaType] }),
              },
            },
            signal,
          }),
        ),
      ),
    [projectId, wanted, state, sourceId, mediaType],
  );
  const filtered =
    search !== '' || state !== 'present' || sourceId !== 'all' || mediaType !== 'all';

  const chosen = Array.from({ length: rows.count }, (_, index) => rows.at(index)).filter(
    (row): row is Document => row !== undefined && selected.has(row.id),
  );

  return (
    <div className="nx-stack">
      <PageHeader title="Documents">
        Every document of this project, with its state. Only documents that are ready become
        training pairs.
      </PageHeader>
      <Toolbar label="Filters">
        <SearchField
          label="Search by name"
          placeholder="Search by name"
          value={search}
          onChange={setSearch}
        />
        <SelectField<StateFilter>
          label="State"
          value={state}
          onChange={setState}
          options={[
            { value: 'present', label: 'All that are at the source' },
            { value: 'unknown_access', label: 'Not known who may see them' },
            ...Object.entries(DOCUMENT_STATES).map(([value, { words }]) => ({
              value: value as StateFilter,
              label: words,
            })),
          ]}
        />
        <SelectField
          label="Source"
          value={sourceId}
          onChange={setSourceId}
          options={[
            { value: 'all', label: 'All sources' },
            ...(sources.status === 'ready' ? sources.data.items : []).map((source) => ({
              value: source.id,
              label: source.name,
            })),
          ]}
        />
        <SelectField
          label="Type"
          value={mediaType}
          onChange={setMediaType}
          options={[
            { value: 'all', label: 'All types' },
            ...Object.entries(MEDIA_TYPES).map(([value, label]) => ({ value, label })),
          ]}
        />
      </Toolbar>
      <DataTable
        label="Documents"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={setOpen}
        selected={selected}
        onSelectedChange={setSelected}
        selectionActions={
          chosen.length > 0 && <CompareReaders projectId={projectId} documents={chosen} />
        }
        whenEmpty={
          filtered ? (
            <EmptyState
              title="No document matches"
              action={
                <Button
                  onClick={() => {
                    setSearch('');
                    setState('present');
                    setSourceId('all');
                    setMediaType('all');
                  }}
                >
                  Clear the filters
                </Button>
              }
            />
          ) : (
            <EmptyState
              title="No documents yet"
              action={
                <Link to={`/sources?project=${encodeURIComponent(projectId)}`}>
                  Connect a source or add files
                </Link>
              }
            >
              Training pairs are made from documents, and each pair links back to its page.
            </EmptyState>
          )
        }
      />
      <SidePanel open={open !== null} title={open?.name ?? ''} onClose={() => setOpen(null)}>
        {open && <Details document={open} />}
      </SidePanel>
    </div>
  );
}

function Details({ document }: { document: Document }) {
  return (
    <div className="nx-stack">
      <div className="nx-row">
        <DocumentStateLabel state={document.state} />
        {document.digest !== null && (
          <WhoMaySee documentId={document.id} projectId={document.project_id} />
        )}
      </div>
      {document.state_reason && (
        <Notice tone="warn" title={document.state_reason}>
          {document.state_next_step}
        </Notice>
      )}
      {document.page_count !== null && (
        <p>
          <Link
            to={`/sources/documents/${document.id}?project=${encodeURIComponent(document.project_id)}`}
          >
            Read the text beside its pages
          </Link>
        </p>
      )}
      <KeyValueList
        items={[
          { label: 'Source', value: document.source_name },
          { label: 'Path', value: document.path },
          ...(document.also_at ?? []).map((place) => ({
            label: 'Also at',
            value: `${place.path} (${place.source_name})`,
          })),
          { label: 'Type', value: mediaTypeWords(document.media_type) },
          { label: 'Size', value: formatBytes(document.size_bytes) },
          { label: 'Pages', value: document.page_count ?? 'not known' },
          { label: 'Version', value: document.version || 'none stored yet' },
          { label: 'Author', value: document.author ?? 'not known' },
          {
            label: 'Changed',
            value: document.modified_at ? formatDateTime(document.modified_at) : 'not known',
          },
          { label: 'First seen', value: formatDateTime(document.first_seen_at) },
          { label: 'Last seen', value: formatDateTime(document.last_seen_at) },
          { label: 'Digest (SHA-256)', value: <code>{document.digest ?? 'not stored'}</code> },
        ]}
      />
    </div>
  );
}
