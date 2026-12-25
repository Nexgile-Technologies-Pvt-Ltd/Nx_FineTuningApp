import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  formatShare,
  Load,
  Notice,
  PageHeader,
  SelectField,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { Content, type Passage } from './Passages';
import { type Comparison, READER_WORDS, type ReaderKind, readersAddress } from './readers';
import { passageWords } from './words';

type Side = Schemas['ComparedSide'];
type Compared = Schemas['ComparedDocument'];

const LOOK_EVERY_MS = 1000;

/** The same documents, read by two readers: first the numbers, then both texts (SRC-11). */
export function ComparisonScreen({ params }: ScreenProps) {
  const id = params['comparisonId'] ?? '';
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/comparisons/{comparison_id}', {
          params: { path: { comparison_id: id } },
          signal,
        }),
      ),
    [id],
  );
  const isWaiting = state.status === 'ready' && state.data.state === 'waiting';
  const reload = state.status === 'loading' ? undefined : state.reload;
  useEffect(() => {
    if (!isWaiting || !reload) return undefined;
    const timer = setInterval(reload, LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [isWaiting, reload]);
  return (
    <Load state={state} loadingLabel="Loading the comparison">
      {(comparison) => <Details comparison={comparison} />}
    </Load>
  );
}

interface Row {
  document: Compared;
  reader: ReaderKind;
  side: Side | undefined;
}

type Count = 'page_count' | 'word_count' | 'heading_count' | 'table_count' | 'cell_count';

/** Nothing instead of 0 when the reader could not read the file, because 0 would be a result. */
const count = (side: Side | undefined, what: Count) =>
  side && !side.problem ? formatNumber(side[what]) : '';

const number = { align: 'end', minWidth: 5, grow: 0 } as const;

const columns: Array<Column<Row>> = [
  { id: 'name', header: 'Document', cell: ({ document }) => document.name, minWidth: 10, grow: 3 },
  { id: 'reader', header: 'Reader', cell: ({ reader }) => READER_WORDS[reader], minWidth: 9 },
  { id: 'pages', header: 'Pages', cell: ({ side }) => count(side, 'page_count'), ...number },
  { id: 'words', header: 'Words', cell: ({ side }) => count(side, 'word_count'), ...number },
  {
    id: 'headings',
    header: 'Headings',
    cell: ({ side }) => count(side, 'heading_count'),
    ...number,
    minWidth: 6,
  },
  { id: 'tables', header: 'Tables', cell: ({ side }) => count(side, 'table_count'), ...number },
  { id: 'cells', header: 'Cells', cell: ({ side }) => count(side, 'cell_count'), ...number },
  { id: 'time', header: 'Seconds', cell: ({ side }) => secondsWords(side), ...number, minWidth: 6 },
  { id: 'result', header: 'Result', cell: ({ side }) => resultWords(side), minWidth: 11, grow: 2 },
];

function secondsWords(side: Side | undefined): string {
  if (!side || side.problem) return '';
  return formatNumber(side.seconds, { maximumFractionDigits: 1 });
}

function resultWords(side: Side | undefined): string {
  if (!side) return 'Not read yet';
  if (side.problem) return side.problem;
  if (side.confidence === null) return 'It does not say how sure it is';
  return `Confidence ${side.confidence.toFixed(2)}`;
}

function Details({ comparison }: { comparison: Comparison }) {
  const [chosen, setChosen] = useState(comparison.documents[0]?.document_id ?? '');
  const project = `project=${encodeURIComponent(comparison.project_id)}`;
  const rows = comparison.documents.flatMap((document) =>
    comparison.readers.map((reader) => ({
      document,
      reader,
      side: document.sides.find((side) => side.reader === reader),
    })),
  );
  const document = comparison.documents.find(({ document_id }) => document_id === chosen);
  return (
    <div className="nx-stack">
      <PageHeader
        title="Two readers compared"
        trail={<Link to={readersAddress(comparison.project_id)}>Readers</Link>}
      >
        Started by {comparison.made_by}, {formatDateTime(comparison.made_at)}. The documents did not
        change.
      </PageHeader>
      {comparison.state === 'waiting' && (
        <div>
          <StatusLabel tone="info" icon="stateRunning">
            The documents are being read
          </StatusLabel>
        </div>
      )}
      {comparison.state === 'stopped' && (
        <Notice tone="warn" title="The comparison was stopped before it had read everything.">
          Start a new one from the <Link to={`/sources/documents?${project}`}>documents</Link>.
        </Notice>
      )}
      <DataTable
        label="What each reader found"
        columns={columns}
        rows={rows}
        rowId={(row) => `${row.document.document_id}/${row.reader}`}
        onOpenRow={(row) => setChosen(row.document.document_id)}
      />
      {document && (
        <Card
          title={document.name}
          actions={
            comparison.documents.length > 1 && (
              <SelectField
                label="Document"
                value={chosen}
                onChange={setChosen}
                options={comparison.documents.map(({ document_id, name }) => ({
                  value: document_id,
                  label: name,
                }))}
              />
            )
          }
        >
          {document.same_words !== null && (
            <p>
              Both readers found {formatShare(document.same_words)} of the words. The order can
              still be different.
            </p>
          )}
          <Texts key={document.document_id} comparison={comparison} document={document} />
        </Card>
      )}
    </div>
  );
}

type Show = 'all' | 'table' | 'heading';

const SHOWN: Record<Show, (passage: Passage) => boolean> = {
  all: () => true,
  table: (passage) => passage.table !== null,
  heading: (passage) => passage.kind === 'heading' || passage.kind === 'title',
};

function Texts({ comparison, document }: { comparison: Comparison; document: Compared }) {
  const hasTables = document.sides.some((side) => side.table_count > 0);
  const [chosen, setChosen] = useState<Show | null>(null);
  const show = chosen ?? (hasTables ? 'table' : 'all');
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/comparisons/{comparison_id}/documents/{document_id}', {
          params: {
            path: { comparison_id: comparison.id, document_id: document.document_id },
          },
          signal,
        }),
      ),
    [comparison.id, document.document_id, document.sides.length],
  );
  return (
    <>
      <SelectField<Show>
        label="Show"
        value={show}
        onChange={setChosen}
        options={[
          { value: 'all', label: 'The whole text' },
          { value: 'table', label: 'Only the tables' },
          { value: 'heading', label: 'Only the headings' },
        ]}
      />
      <Load state={state} loadingLabel="Loading both texts">
        {(texts) => (
          <div className="sources-reader">
            {texts.map(({ reader, text }) => (
              <section key={reader} aria-label={READER_WORDS[reader]}>
                <h3>{READER_WORDS[reader]}</h3>
                {text ? (
                  <Found passages={text.passages.filter(SHOWN[show])} show={show} />
                ) : (
                  <EmptyState title="No text">
                    {resultWords(document.sides.find((side) => side.reader === reader))}
                  </EmptyState>
                )}
              </section>
            ))}
          </div>
        )}
      </Load>
    </>
  );
}

const AT_ONCE = 100;
const NOTHING: Record<Show, string> = {
  all: 'No text',
  table: 'No table',
  heading: 'No heading',
};

function Found({ passages, show }: { passages: readonly Passage[]; show: Show }) {
  const [shown, setShown] = useState(AT_ONCE);
  if (passages.length === 0) return <EmptyState title={NOTHING[show]} />;
  return (
    <div className="nx-stack">
      <ol className="sources-passages">
        {passages.slice(0, shown).map((passage) => (
          <li key={passage.id} className="sources-passage" data-kind={passage.kind}>
            <span className="sources-passage-note">{formatNumber(passage.index + 1)}</span>
            <div>
              <p className="sources-passage-note">{passageWords(passage)}</p>
              <Content passage={passage} />
            </div>
          </li>
        ))}
      </ol>
      {passages.length > shown && (
        <div>
          <Button size="small" onClick={() => setShown(shown + AT_ONCE)}>
            {`Show more of ${formatNumber(passages.length)} passages`}
          </Button>
        </div>
      )}
    </div>
  );
}
