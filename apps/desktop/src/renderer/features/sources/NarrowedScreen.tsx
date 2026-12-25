import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  SelectField,
  SidePanel,
  TextField,
  Toolbar,
  useCursorRows,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { NoProject, projectOf } from './project';
import { asPage, loadSources } from './requests';
import { documentsWords } from './sharing';
import { WhoList } from './WhoMaySee';

type Narrowed = Schemas['NarrowedDocument'];
type Trace = Schemas['TraceView'];

/** What the engine takes in one request. */
const MOST_AT_ONCE = 200;

/** Documents that somebody could see before and may not see now, with what was made from them. */
export function NarrowedScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  if (!projectId) return <NoProject />;
  return <Documents projectId={projectId} firstSource={props.query.get('source') ?? 'all'} />;
}

function Documents({ projectId, firstSource }: { projectId: string; firstSource: string }) {
  const [sourceId, setSourceId] = useState(firstSource);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [open, setOpen] = useState<Narrowed | null>(null);
  const [settling, setSettling] = useState<readonly Narrowed[] | null>(null);
  const sources = useRequest((signal) => loadSources(projectId, signal), [projectId]);
  const rows = useCursorRows<Narrowed>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/sources/access/narrowed', {
            params: {
              query: {
                project_id: projectId,
                limit,
                ...(cursor ? { cursor } : {}),
                ...(sourceId === 'all' ? {} : { source_id: sourceId }),
              },
            },
            signal,
          }),
        ),
      ),
    [projectId, sourceId],
  );
  const chosen = Array.from({ length: rows.count }, (_, index) => rows.at(index)).filter(
    (row): row is Narrowed => row !== undefined && selected.has(row.document_id),
  );
  const columns: Array<Column<Narrowed>> = [
    {
      id: 'name',
      header: 'Document',
      cell: (row) => <span title={row.path}>{row.name}</span>,
      minWidth: 13,
      grow: 2,
    },
    {
      id: 'lost',
      header: 'Who may not see it any more',
      cell: (row) => <span title={row.lost.join(', ')}>{lostWords(row)}</span>,
      minWidth: 14,
      grow: 2,
    },
    { id: 'since', header: 'Since', cell: (row) => formatDateTime(row.at), minWidth: 11 },
    {
      id: 'made',
      header: 'Made from it',
      cell: (row) => <MadeWords documentId={row.document_id} />,
      minWidth: 15,
      grow: 2,
    },
  ];
  return (
    <div className="nx-stack">
      <PageHeader
        title="Fewer people may see them"
        trail={<Link to={`/sources?project=${encodeURIComponent(projectId)}`}>Sources</Link>}
      >
        People lost their access to these documents at the source. Datasets and models that were
        made from them before can still show them what they contained. The app switches nothing off
        by itself.
      </PageHeader>
      <Toolbar label="Filters">
        <SelectField
          label="Source"
          value={sourceId}
          onChange={(value) => {
            setSourceId(value);
            setSelected(new Set());
          }}
          options={[
            { value: 'all', label: 'All sources' },
            ...(sources.status === 'ready' ? sources.data.items : []).map((source) => ({
              value: source.id,
              label: source.name,
            })),
          ]}
        />
      </Toolbar>
      <DataTable
        label="Documents that fewer people may see"
        columns={columns}
        rows={rows}
        rowId={(row) => row.document_id}
        onOpenRow={setOpen}
        selected={selected}
        onSelectedChange={setSelected}
        selectionActions={
          chosen.length > 0 && (
            <Button size="small" onClick={() => setSettling(chosen.slice(0, MOST_AT_ONCE))}>
              Take {documentsWords(Math.min(chosen.length, MOST_AT_ONCE))} off the list
            </Button>
          )
        }
        whenEmpty={
          <EmptyState title="Nobody has lost access">
            When somebody may not see a document any more, it appears here with the datasets and
            models that were made from it.
          </EmptyState>
        }
      />
      <SidePanel open={open !== null} title={open?.name ?? ''} onClose={() => setOpen(null)}>
        {open && <Details row={open} projectId={projectId} onSettle={() => setSettling([open])} />}
      </SidePanel>
      <Dialog
        open={settling !== null}
        title={`Take ${documentsWords(settling?.length ?? 0)} off the list`}
        onClose={() => setSettling(null)}
      >
        {settling && (
          <SettleForm
            projectId={projectId}
            rows={settling}
            onCancel={() => setSettling(null)}
            onDone={(result) => {
              setSettling(null);
              setOpen(null);
              setSelected(new Set());
              announce(settledWords(result));
              rows.reload();
            }}
          />
        )}
      </Dialog>
    </div>
  );
}

function lostWords({ lost, lost_count: count }: Narrowed): string {
  if (lost.length === 0) return 'The source does not say it any more';
  const shown = lost.slice(0, 3);
  const more = count - shown.length;
  return more > 0 ? `${shown.join(', ')} and ${formatNumber(more)} more` : shown.join(', ');
}

function settledWords({ done, not_done: left }: Schemas['SettledResult']): string {
  const words = `${documentsWords(done)} taken off the list.`;
  return left > 0
    ? `${words} ${documentsWords(left)} changed after you had looked, so they stay.`
    : words;
}

/** The datasets and model versions that a document went into, from the lineage. */
function useMade(documentId: string) {
  return useRequest(
    async (signal): Promise<Trace | null> => {
      const { data, response } = await engine.GET('/api/v1/registry/trace', {
        params: {
          query: {
            id: documentId,
            kind: 'document',
            direction: 'forward',
            only: ['dataset_version', 'version'],
            limit: 100,
          },
        },
        signal,
      });
      return response.status === 404 ? null : (data ?? null);
    },
    [documentId],
  );
}

function madeWords(trace: Trace | null): string {
  const count = (kind: string) => trace?.groups.find((group) => group.kind === kind)?.count ?? 0;
  const datasets = count('dataset_version');
  const versions = count('version');
  if (datasets + versions === 0) return 'Nothing yet';
  return [
    datasets > 0 ? plural(datasets, 'dataset version', 'dataset versions') : '',
    versions > 0 ? plural(versions, 'model version', 'model versions') : '',
  ]
    .filter(Boolean)
    .join(', ');
}

function MadeWords({ documentId }: { documentId: string }) {
  const state = useMade(documentId);
  if (state.status === 'loading') return <span>Looking</span>;
  if (state.status !== 'ready') return <span>Not known. Open the document to try again</span>;
  return <span>{madeWords(state.data)}</span>;
}

function Details(props: { row: Narrowed; projectId: string; onSettle: () => void }) {
  const { row, projectId } = props;
  const made = useMade(row.document_id);
  const access = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/documents/{document_id}/access', {
          params: { path: { document_id: row.document_id } },
          signal,
        }),
      ),
    [row.document_id],
  );
  const project = `project=${encodeURIComponent(projectId)}`;
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Source', value: row.source_name },
          {
            label: 'Path',
            value: <Link to={`/sources/documents/${row.document_id}?${project}`}>{row.path}</Link>,
          },
          { label: 'Since', value: formatDateTime(row.at) },
          { label: 'Lost the access', value: lostWords(row) },
        ]}
      />
      <h3>Made from it</h3>
      <Load state={made} loadingLabel="Looking for datasets and models">
        {(trace) => <Made trace={trace} />}
      </Load>
      <h3>Who may see it now</h3>
      <Load state={access} loadingLabel="Loading who may see it">
        {(found) =>
          found.state === 'unknown' ? (
            <p>Not known, so it counts as restricted. {found.note}</p>
          ) : (
            <WhoList gates={found.gates} />
          )
        }
      </Load>
      <div>
        <Button onClick={props.onSettle}>Take it off the list</Button>
      </div>
    </div>
  );
}

function Made({ trace }: { trace: Trace | null }) {
  const nodes = trace?.nodes ?? [];
  if (nodes.length === 0) return <p>No dataset and no model has used this document.</p>;
  const total = trace?.groups.reduce((sum, { count }) => sum + count, 0) ?? 0;
  return (
    <>
      <Notice tone="warn" title="These can show what the document contained.">
        Make a new version of the dataset without it, and train again. Until then, look at who may
        use each model.
      </Notice>
      <ul className="sources-who">
        {nodes.map(({ kind, id, label, screen_path: path }) => (
          <li key={`${kind} ${id}`}>
            {path ? <Link to={path}>{label}</Link> : <strong>{label}</strong>}
            <span className="sources-passage-note">
              {kind === 'version' ? 'Model version' : 'Dataset version'}
            </span>
          </li>
        ))}
      </ul>
      {total > nodes.length && <p>And {formatNumber(total - nodes.length)} more.</p>}
    </>
  );
}

function SettleForm(props: {
  projectId: string;
  rows: readonly Narrowed[];
  onDone: (result: Schemas['SettledResult']) => void;
  onCancel: () => void;
}) {
  const { projectId, rows } = props;
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({
      reason: reason.trim() ? null : 'Write in a few words what you did.',
    }),
    onSubmit: async ({ reason }) => {
      const times = rows.map(({ at }) => at).sort();
      props.onDone(
        await unwrap(
          engine.POST('/api/v1/sources/access/narrowed/settle', {
            body: {
              project_id: projectId,
              document_ids: rows.map(({ document_id }) => document_id),
              reason: reason.trim(),
              as_of: times.at(-1) ?? '',
            },
          }),
        ),
      );
    },
  });
  return (
    <Form form={form} submitLabel="Take off the list" onCancel={props.onCancel}>
      <p>
        Do this when you have dealt with the datasets and models that were made from them. A
        document comes back to the list when somebody else loses the access to it.
      </p>
      <TextField
        label="What you did"
        hint="For example: trained again without them, version 12 is out of use. The activity log keeps it."
        maxLength={280}
        {...form.field('reason')}
      />
    </Form>
  );
}
