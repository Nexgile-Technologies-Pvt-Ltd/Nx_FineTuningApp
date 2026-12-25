import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  EmptyState,
  formatNumber,
  Load,
  Notice,
  NumberField,
  PageHeader,
  parseNumber,
  SelectField,
  Toolbar,
  type Problem,
  ErrorState,
  announce,
  toProblem,
  useRequest,
  useUnsavedChanges,
} from '@nexgile/ui';
import { type FormEvent, useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { Decide } from './Decide';
import { EarlierCorrections } from './EarlierCorrections';
import { EditPassages } from './EditPassages';
import { History } from './History';
import { heldAddress } from './held';
import { FirstPage, PagePicture } from './PagePicture';
import { Passages } from './Passages';
import {
  asCorrection,
  changeCount,
  changesWords,
  type Draft,
  NO_CHANGES,
  nextWaiting,
  queueAddress,
  type Review,
  reviewAddress,
  withEarlier,
} from './review';
import { WhoMaySee } from './WhoMaySee';
import { DocumentStateLabel, methodWords } from './words';
import './sources.css';

type Document = Schemas['Document'];
type DocumentPage = Schemas['DocumentPage'];
type Passage = Schemas['DocumentPage']['passages'][number];

/** What a link can ask for. Others link here to show the source of a chunk or a pair. */
interface Wanted {
  version: number | null;
  page: number | null;
  /** The ID of a passage. */
  passage: string | null;
  /** Characters in the text of the document, as `positions` count them. */
  start: number | null;
  end: number | null;
  /** The group of the queue that this document was opened from. Empty means all of them. */
  queue: string | null;
}

/** How often to look while a document is read. */
const LOOK_EVERY_MS = 1000;

function numberOf(query: URLSearchParams, name: string): number | null {
  const value = Number.parseInt(query.get(name) ?? '', 10);
  return Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function isWanted(passage: Passage, { passage: id, start, end }: Wanted): boolean {
  if (id !== null) return passage.id === id;
  if (start === null) return false;
  return passage.start < (end ?? start + 1) && passage.end > start;
}

/** `/sources/documents/<id>?version=2&page=3&passage=<id>` or `...&start=120&end=480` */
export function DocumentScreen({ params, query }: ScreenProps) {
  const documentId = params['documentId'] ?? '';
  const wanted: Wanted = {
    version: numberOf(query, 'version'),
    page: numberOf(query, 'page'),
    passage: query.get('passage'),
    start: numberOf(query, 'start'),
    end: numberOf(query, 'end'),
    queue: query.get('queue'),
  };
  const { version } = wanted;
  const needsPlace = wanted.page === null && (wanted.passage !== null || wanted.start !== null);
  const state = useRequest(
    async (signal) => {
      const options = {
        params: { path: { document_id: documentId }, query: version === null ? {} : { version } },
        signal,
      };
      // An older version is only there to look at. Decisions are about the newest one.
      const [document, review] = await Promise.all([
        unwrap(engine.GET('/api/v1/sources/documents/{document_id}', options)),
        version === null
          ? unwrap(
              engine.GET('/api/v1/sources/documents/{document_id}/review', {
                params: { path: { document_id: documentId } },
                signal,
              }),
            )
          : null,
      ]);
      if (!needsPlace) return { document, review, firstPage: 1 };
      const text = await unwrap(
        engine.GET('/api/v1/sources/documents/{document_id}/text', options),
      );
      const found = text.passages.find((passage) => isWanted(passage, wanted));
      return { document, review, firstPage: found?.positions[0]?.page ?? 1 };
    },
    [documentId, version],
  );
  const reloadNow = state.reload;
  const reload = useCallback(() => reloadNow(), [reloadNow]);
  const isReading = state.status === 'ready' && state.data.review?.is_reading === true;
  useEffect(() => {
    if (!isReading) return undefined;
    const timer = setInterval(reload, LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [isReading, reload]);
  return (
    <Load state={state} loadingLabel="Loading the document">
      {({ document, review, firstPage }) => (
        <Reader
          key={`${document.id} ${review?.text_id}`}
          document={document}
          review={review}
          wanted={wanted}
          number={wanted.page || firstPage}
          reload={reload}
        />
      )}
    </Load>
  );
}

function Reader(props: {
  document: Document;
  review: Review | null;
  wanted: Wanted;
  number: number;
  reload: () => void;
}) {
  const { document, review, wanted, number, reload } = props;
  const { queue } = wanted;
  const navigate = useNavigate();
  const [, setQuery] = useSearchParams();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [isGoing, setGoing] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  useUnsavedChanges(draft !== null && changeCount(draft) > 0);
  const hasText = review === null || review.text_id !== null;
  const state = useRequest(
    async (signal) =>
      hasText
        ? unwrap(
            engine.GET('/api/v1/sources/documents/{document_id}/pages/{number}', {
              params: {
                path: { document_id: document.id, number },
                query: wanted.version === null ? {} : { version: wanted.version },
              },
              signal,
            }),
          )
        : null,
    [document.id, wanted.version, number, review?.text_id],
  );

  /** The address keeps the place, so a reload or a copied link shows the same. */
  function show(changes: Record<string, string | null>) {
    setQuery(
      (old) => {
        const next = new URLSearchParams(old);
        for (const [name, value] of Object.entries(changes)) {
          if (value === null) next.delete(name);
          else next.set(name, value);
        }
        return next;
      },
      { replace: true },
    );
  }
  async function goOn() {
    if (queue === null) {
      reload();
      return;
    }
    const next = await nextWaiting(document, queue);
    void navigate(next ? reviewAddress(next, queue) : queueAddress(document.project_id));
  }
  async function skip() {
    setGoing(true);
    setProblem(null);
    try {
      await goOn();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setGoing(false);
    }
  }
  const project = `project=${encodeURIComponent(document.project_id)}`;
  const goTo = (page: number) =>
    show({ page: String(page), passage: null, start: null, end: null });

  return (
    <div className="nx-stack">
      <PageHeader
        title={document.name}
        trail={
          queue === null ? (
            <Link to={`/sources/documents?${project}`}>Documents</Link>
          ) : (
            <Link to={queueAddress(document.project_id, queue)}>Documents to check</Link>
          )
        }
        actions={
          <>
            <Link
              to={`/registry/trace?kind=document&id=${document.id}&direction=forward&${project}`}
            >
              What was made from it
            </Link>
            {queue !== null && (
              <Button icon="chevronRight" busy={isGoing} onClick={() => void skip()}>
                Next document
              </Button>
            )}
          </>
        }
      >
        From {document.source_name}
        {document.folder && `, ${document.folder}`}
      </PageHeader>
      <div className="nx-row">
        <DocumentStateLabel state={document.state} />
        {wanted.version !== null && <span>Version {wanted.version}</span>}
        {document.corrected && <span>A person corrected this text.</span>}
        <WhoMaySee documentId={document.id} projectId={document.project_id} />
      </div>
      {problem && <ErrorState problem={problem} compact />}
      {(document.state === 'held' || document.held_version !== null) && (
        <Notice
          tone="info"
          title={
            document.state === 'held'
              ? 'Nothing uses this until somebody has released it.'
              : 'The file at the source is a newer version, which was held back or rejected.'
          }
          action={<Link to={heldAddress(document.project_id)}>Held back</Link>}
        >
          {document.held_version !== null && 'This version stays in use.'}
        </Notice>
      )}
      {review ? (
        <Decide
          document={document}
          review={review}
          isEditing={draft !== null}
          onEdit={() => setDraft(NO_CHANGES)}
          onDecided={goOn}
        />
      ) : (
        document.state_reason && (
          <Notice tone="warn" title={document.state_reason}>
            {document.state_next_step}
          </Notice>
        )
      )}
      {review && review.earlier.length > 0 && (
        <EarlierCorrections
          key={review.text_id}
          items={review.earlier}
          goTo={goTo}
          onUse={(item) => setDraft((old) => withEarlier(old ?? NO_CHANGES, item))}
        />
      )}
      {review?.text_id && draft !== null && (
        <SaveCorrection
          document={document}
          textId={review.text_id}
          draft={draft}
          onSaved={async () => {
            setDraft(null);
            await goOn();
          }}
          onDrop={() => setDraft(null)}
        />
      )}
      <Load
        state={state}
        loadingLabel={`Loading page ${formatNumber(number)}`}
        isEmpty={(page) => page?.page_count === 0}
        whenEmpty={<EmptyState title="This document has no text" />}
      >
        {(page) =>
          page ? (
            <OnePage
              document={document}
              page={page}
              chosen={page.passages.filter((passage) => isWanted(passage, wanted))}
              goTo={goTo}
              onChoose={(passage) =>
                show({ page: String(page.number), passage: passage.id, start: null, end: null })
              }
              draft={draft}
              change={(change) => setDraft((old) => change(old ?? NO_CHANGES))}
            />
          ) : (
            <FirstPage document={document} />
          )
        }
      </Load>
      {review && <History documentId={document.id} change={review} />}
    </div>
  );
}

/** Stays in sight while a person types, on every page of the document. */
function SaveCorrection(props: {
  document: Document;
  textId: string;
  draft: Draft;
  onSaved: () => Promise<void>;
  onDrop: () => void;
}) {
  const { document, textId, draft, onSaved, onDrop } = props;
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const count = changeCount(draft);

  async function save() {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/sources/documents/{document_id}/correct', {
          params: { path: { document_id: document.id } },
          body: asCorrection(draft, textId),
        }),
      );
      announce(`“${document.name}” is corrected.`);
      await onSaved();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <div className="sources-save">
      <Toolbar label="Your correction">
        <Button
          variant="primary"
          busy={busy}
          onClick={() => void save()}
          blockedReason={count === 0 ? 'Change the text below first.' : null}
        >
          {count === 0 ? 'Save' : `Save ${changesWords(count)}`}
        </Button>
        <Button onClick={onDrop}>{count === 0 ? 'Stop correcting' : 'Drop them'}</Button>
        <p>The corrected text is used from then on. The old one is kept in the history.</p>
      </Toolbar>
      {problem && <ErrorState problem={problem} compact />}
    </div>
  );
}

function OnePage(props: {
  document: Document;
  page: DocumentPage;
  chosen: readonly Passage[];
  goTo: (page: number) => void;
  onChoose: (passage: Passage) => void;
  /** A correction that is being typed, or null while a person only reads. */
  draft: Draft | null;
  change: (change: (draft: Draft) => Draft) => void;
}) {
  const { document, page, chosen, goTo, onChoose, draft, change } = props;
  const [size, setSize] = useState('100');
  // HTML, Word and similar files have no pages, so there is nothing to put beside the text.
  const hasPlaces = page.passages.some(({ positions }) => positions.some(({ box }) => box));
  const hasPicture = hasPlaces || page.width > 0;
  const text = (
    <Card title={page.page_count > 1 ? `Text of page ${formatNumber(page.number)}` : 'Text'}>
      {draft ? (
        <EditPassages
          page={page}
          draft={draft}
          change={change}
          onChoose={hasPlaces ? onChoose : null}
        />
      ) : (
        <Passages page={page} chosen={chosen} onChoose={hasPlaces ? onChoose : null} goTo={goTo} />
      )}
    </Card>
  );
  return (
    <>
      {page.document_notes.map((note) => (
        <Notice key={note} tone="info">
          {note}
        </Notice>
      ))}
      <Toolbar label="Which page to show">
        {page.page_count > 1 && <PageChoice page={page} goTo={goTo} />}
        {hasPicture && (
          <SelectField
            label="Size of the page"
            value={size}
            onChange={setSize}
            options={[
              { value: '100', label: 'Whole width' },
              { value: '150', label: '150 %' },
              { value: '200', label: '200 %' },
            ]}
          />
        )}
        <p>
          {methodWords(page)}
          {page.note && ` ${page.note}`}
        </p>
      </Toolbar>
      {hasPicture ? (
        <div className="sources-reader">
          <PagePicture
            document={document}
            page={page}
            chosen={chosen}
            onChoose={onChoose}
            zoom={Number(size)}
          />
          {text}
        </div>
      ) : (
        text
      )}
    </>
  );
}

function PageChoice({ page, goTo }: { page: DocumentPage; goTo: (page: number) => void }) {
  const { number, page_count: count } = page;
  const [typed, setTyped] = useState(String(number));
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setTyped(String(number));
    setError(null);
  }, [number]);

  function submit(event: FormEvent) {
    event.preventDefault();
    const wanted = parseNumber(typed);
    if (wanted === null || !Number.isInteger(wanted) || wanted < 1 || wanted > count) {
      setError(`Enter a page from 1 to ${formatNumber(count)}.`);
    } else {
      goTo(wanted);
    }
  }

  return (
    <form className="nx-row" onSubmit={submit}>
      <Button
        icon="chevronLeft"
        onClick={() => goTo(number - 1)}
        blockedReason={number === 1 ? 'This is the first page.' : null}
      >
        Previous page
      </Button>
      <NumberField
        className="sources-page-number"
        label="Page"
        value={typed}
        onChange={setTyped}
        error={error}
        unit={`of ${formatNumber(count)}`}
      />
      <Button
        icon="chevronRight"
        onClick={() => goTo(number + 1)}
        blockedReason={number === count ? 'This is the last page.' : null}
      >
        Next page
      </Button>
    </form>
  );
}
