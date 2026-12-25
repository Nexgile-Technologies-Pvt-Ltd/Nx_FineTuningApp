/** Lineage in both directions (REG-3): a picture of the groups, and a list of each. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatNumber,
  Icon,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  SidePanel,
  StatusLabel,
  toProblem,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import './registry.css';
import { saveFile } from './save';
import { Digest } from './words';

type Trace = Schemas['TraceView'];
type Node = Schemas['NodeView'];
type Kind = Schemas['NodeKind'];
type Direction = Schemas['Direction'];

const KINDS: Record<Kind, { one: string; many: string }> = {
  folder: { one: 'Folder', many: 'Folders' },
  document: { one: 'Document', many: 'Documents' },
  chunk: { one: 'Passage', many: 'Passages' },
  row: { one: 'Row', many: 'Rows' },
  dataset_version: { one: 'Dataset version', many: 'Dataset versions' },
  teacher: { one: 'Teacher', many: 'Teachers' },
  run: { one: 'Run', many: 'Runs' },
  base_model: { one: 'Base model', many: 'Base models' },
  version: { one: 'Model version', many: 'Model versions' },
  evaluation: { one: 'Evaluation', many: 'Evaluations' },
  test_set_version: { one: 'Test set version', many: 'Test set versions' },
  decision: { one: 'Decision', many: 'Decisions' },
};

/** From left to right, as one thing goes into the next. */
const STEPS: ReadonlyArray<readonly Kind[]> = [
  ['folder'],
  ['document'],
  ['chunk'],
  ['row', 'teacher'],
  ['dataset_version', 'base_model'],
  ['run'],
  ['version'],
  ['evaluation', 'test_set_version', 'decision'],
];

const WITH_VERSION: ReadonlySet<Kind> = new Set(['document', 'base_model', 'teacher']);
const WITH_DIGEST: ReadonlySet<Kind> = new Set([
  'document',
  'chunk',
  'row',
  'dataset_version',
  'base_model',
]);
/** What the engine can start a trace from. */
const CAN_START: ReadonlySet<Kind> = new Set([
  'folder',
  'document',
  'dataset_version',
  'run',
  'version',
]);

export const tracePath = (kind: Kind, id: string, direction: Direction) =>
  `/registry/trace?${new URLSearchParams({ kind, id, direction })}`;

export function TraceScreen({ query }: ScreenProps) {
  const id = query.get('id') ?? '';
  const kind = query.get('kind') as Kind | null;
  const direction: Direction = query.get('direction') === 'forward' ? 'forward' : 'backward';
  const asked = { id, direction, ...(kind ? { kind } : {}) };
  const trace = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/trace', { params: { query: { ...asked, limit: 1 } }, signal }),
      ),
    [id, kind, direction],
  );
  if (!id) {
    return (
      <EmptyState
        title="Nothing to trace yet"
        action={<Link to="/registry">Open the model versions</Link>}
      >
        Open a model version, then choose “Trace”.
      </EmptyState>
    );
  }
  return (
    <Load state={trace} loadingLabel="Following the links. This can take a moment the first time">
      {(loaded) => <Loaded key={`${kind} ${id} ${direction}`} trace={loaded} asked={asked} />}
    </Load>
  );
}

type Asked = { id: string; direction: Direction; kind?: Kind };

function Loaded({ trace, asked }: { trace: Trace; asked: Asked }) {
  const { root, direction, groups } = trace;
  const [shown, setShown] = useState<Kind | undefined>(() => firstShown(trace));
  const [passage, setPassage] = useState<Node | null>(null);
  const [problem, setProblem] = useState<Problem>();

  async function save(format: 'csv' | 'json') {
    setProblem(undefined);
    try {
      const name = root.label.replaceAll(/[^\p{L}\p{N}._ -]/gu, '_');
      await saveFile(
        '/api/v1/registry/trace/export',
        { ...asked, kind: root.kind, format },
        `Trace of ${name}.${format}`,
      );
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title={`Trace of ${root.label}`}
        trail={<Link to="/registry">Model versions</Link>}
        actions={
          <>
            <Button icon="download" onClick={() => save('csv')}>
              Save as CSV
            </Button>
            <Button icon="download" onClick={() => save('json')}>
              Save as JSON
            </Button>
          </>
        }
      >
        {KINDS[root.kind].one}. {root.deleted && <Deleted />}
      </PageHeader>
      {problem && <ErrorState problem={problem} compact />}
      <nav aria-label="Direction" className="registry-directions">
        <Link
          to={tracePath(root.kind, root.id, 'backward')}
          aria-current={direction === 'backward' ? 'page' : undefined}
        >
          What it was made from
        </Link>
        <Link
          to={tracePath(root.kind, root.id, 'forward')}
          aria-current={direction === 'forward' ? 'page' : undefined}
        >
          What it went into
        </Link>
      </nav>
      <Gaps trace={trace} />
      {groups.length === 0 ? (
        <EmptyState
          title={direction === 'forward' ? 'It went into nothing' : 'Nothing is behind it'}
        >
          {direction === 'forward'
            ? 'No dataset and no model version was made from it.'
            : 'This is where the trace starts.'}
        </EmptyState>
      ) : (
        <>
          <Picture trace={trace} shown={shown} onShow={setShown} />
          {shown && <Nodes key={shown} asked={asked} kind={shown} onOpenPassage={setPassage} />}
        </>
      )}
      <SidePanel open={passage !== null} title="Source passage" onClose={() => setPassage(null)}>
        {passage && <Passage node={passage} />}
      </SidePanel>
    </div>
  );
}

/** The list opens with what the person most likely came for. */
function firstShown(trace: Trace): Kind | undefined {
  const wanted: readonly Kind[] =
    trace.direction === 'forward'
      ? ['version', 'dataset_version']
      : ['document', 'dataset_version'];
  const kinds = trace.groups.map((group) => group.kind);
  return wanted.find((kind) => kinds.includes(kind)) ?? kinds[0];
}

function Gaps({ trace }: { trace: Trace }) {
  const errors = trace.gaps.filter((gap) => gap.is_error);
  const known = trace.gaps.filter((gap) => !gap.is_error);
  return (
    <>
      {errors.length > 0 && (
        <Notice tone="bad" title="This trace is not complete">
          <ul>
            {errors.map((gap) => (
              <li key={`${gap.id} ${gap.reason}`}>{gap.reason}</li>
            ))}
          </ul>
          Restore the missing part from a backup, then open this page again.
        </Notice>
      )}
      {known.length > 0 && (
        <Notice tone="info" title="Where the trace ends">
          <ul>
            {known.map((gap) => (
              <li key={`${gap.id} ${gap.reason}`}>{gap.reason}</li>
            ))}
          </ul>
        </Notice>
      )}
    </>
  );
}

function Picture(props: { trace: Trace; shown: Kind | undefined; onShow: (kind: Kind) => void }) {
  const { trace, shown, onShow } = props;
  const count = new Map(trace.groups.map((group) => [group.kind, group.count]));
  const steps = STEPS.map((kinds) =>
    kinds.filter((kind) => count.has(kind) || kind === trace.root.kind),
  ).filter((kinds) => kinds.length > 0);
  return (
    <ol className="registry-flow" aria-label="Steps from the sources to the tests">
      {steps.map((kinds, step) => (
        <li key={kinds.join()}>
          {step > 0 && <Icon name="arrowRight" />}
          <div>
            {kinds.map((kind) => (
              <div key={kind} className="registry-flow-kind">
                {kind === trace.root.kind && (
                  <p className="registry-flow-root">
                    <strong>{trace.root.label}</strong>
                    <span>You are here</span>
                  </p>
                )}
                {count.has(kind) && (
                  <button type="button" aria-pressed={shown === kind} onClick={() => onShow(kind)}>
                    <strong>{formatNumber(count.get(kind))}</strong>
                    <span>{count.get(kind) === 1 ? KINDS[kind].one : KINDS[kind].many}</span>
                  </button>
                )}
              </div>
            ))}
          </div>
        </li>
      ))}
    </ol>
  );
}

const Deleted = () => <StatusLabel tone="quiet">Deleted at its source</StatusLabel>;

function Nodes(props: { asked: Asked; kind: Kind; onOpenPassage: (passage: Node) => void }) {
  const { asked, kind, onOpenPassage } = props;
  const rows = useCursorRows<Node>(
    async ({ cursor, limit, signal }) => {
      const query = { ...asked, only: [kind], limit, ...(cursor ? { cursor } : {}) };
      const page = await unwrap(
        engine.GET('/api/v1/registry/trace', { params: { query }, signal }),
      );
      return { items: page.nodes, nextCursor: page.next_cursor };
    },
    [asked.id, asked.kind, asked.direction, kind],
  );
  const fromSources = kind === 'document' || kind === 'chunk';
  const columns: Column<Node>[] = [
    {
      id: 'name',
      header: KINDS[kind].one,
      cell: (row) => (
        <>
          {row.screen_path ? <Link to={row.screen_path}>{row.label}</Link> : row.label}{' '}
          {row.deleted && <Deleted />}
        </>
      ),
      minWidth: 16,
      grow: 3,
    },
  ];
  if (fromSources) {
    columns.push({
      id: 'rows',
      header: 'Rows made from it',
      cell: (row) => formatNumber(row.rows),
      align: 'end',
    });
  }
  if (WITH_VERSION.has(kind)) {
    columns.push({
      id: 'version',
      header: 'Version',
      cell: (row) => (row.object_version ? shortVersion(row.object_version) : 'Not known'),
    });
  }
  if (WITH_DIGEST.has(kind)) {
    columns.push({
      id: 'digest',
      header: 'SHA-256',
      cell: (row) => (row.digest ? <Digest value={row.digest} /> : 'Not known'),
    });
  }
  if (kind === 'chunk') {
    columns.push({
      id: 'read',
      header: 'Text',
      cell: (row) => (
        <Button size="small" onClick={() => onOpenPassage(row)}>
          Read the passage
        </Button>
      ),
      minWidth: 10,
    });
  } else if (CAN_START.has(kind)) {
    columns.push({
      id: 'next',
      header: 'Go on',
      cell: (row) => (
        <Link to={tracePath(kind, row.id, fromSources ? 'forward' : asked.direction)}>
          {fromSources ? 'What it went into' : 'Trace from here'}
        </Link>
      ),
      minWidth: 10,
    });
  }
  return (
    <section aria-label={KINDS[kind].many}>
      <h2>{KINDS[kind].many}</h2>
      <DataTable label={KINDS[kind].many} columns={columns} rows={rows} rowId={(row) => row.id} />
    </section>
  );
}

/** A commit or a digest is long. Eight characters are enough to know it. */
const shortVersion = (text: string) => (/^[0-9a-f]{40,}$/.test(text) ? text.slice(0, 8) : text);

function Passage({ node }: { node: Node }) {
  const { id } = node;
  const passage = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/trace/passages/{chunk_id}', {
          params: { path: { chunk_id: id } },
          signal,
        }),
      ),
    [id],
  );
  if (passage.status === 'error' && passage.problem.code === 'curation.chunk_not_found') {
    return (
      <Notice tone="warn" title="The text of this passage is no longer in the app">
        <p>
          It was {node.label}. The document was removed, or it was read again since. The rows made
          from this passage still keep its name and its SHA-256.
        </p>
        <Link to={tracePath('chunk', id, 'forward')}>What this passage went into</Link>
      </Notice>
    );
  }
  return (
    <Load state={passage} loadingLabel="Loading the passage">
      {(data) => (
        <div className="nx-stack">
          <KeyValueList
            items={[
              {
                label: 'Document',
                value: `${data.document_name}, version ${shortVersion(data.document_version)}`,
              },
              ...(data.headings.length > 0
                ? [{ label: 'Heading', value: data.headings.join(' / ') }]
                : []),
            ]}
          />
          <blockquote dir="auto" className="registry-passage">
            {data.text}
          </blockquote>
          <Link to={tracePath('chunk', id, 'forward')}>What this passage went into</Link>
        </div>
      )}
    </Load>
  );
}
