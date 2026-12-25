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
  useRequest,
} from '@nexgile/ui';
import { type FormEvent, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { PagePicture } from './PagePicture';
import { Passages } from './Passages';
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
}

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
  };
  const { version } = wanted;
  const needsPlace = wanted.page === null && (wanted.passage !== null || wanted.start !== null);
  const state = useRequest(
    async (signal) => {
      const options = {
        params: { path: { document_id: documentId }, query: version === null ? {} : { version } },
        signal,
      };
      const document = await unwrap(engine.GET('/api/v1/sources/documents/{document_id}', options));
      if (!needsPlace) return { document, firstPage: 1 };
      const text = await unwrap(
        engine.GET('/api/v1/sources/documents/{document_id}/text', options),
      );
      const found = text.passages.find((passage) => isWanted(passage, wanted));
      return { document, firstPage: found?.positions[0]?.page ?? 1 };
    },
    [documentId, version],
  );
  return (
    <Load state={state} loadingLabel="Loading the document">
      {({ document, firstPage }) => (
        <Reader document={document} wanted={wanted} number={wanted.page || firstPage} />
      )}
    </Load>
  );
}

function Reader(props: { document: Document; wanted: Wanted; number: number }) {
  const { document, wanted, number } = props;
  const [, setQuery] = useSearchParams();
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/documents/{document_id}/pages/{number}', {
          params: {
            path: { document_id: document.id, number },
            query: wanted.version === null ? {} : { version: wanted.version },
          },
          signal,
        }),
      ),
    [document.id, wanted.version, number],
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
  const project = `project=${encodeURIComponent(document.project_id)}`;
  const goTo = (page: number) =>
    show({ page: String(page), passage: null, start: null, end: null });

  return (
    <div className="nx-stack">
      <PageHeader
        title={document.name}
        trail={<Link to={`/sources/documents?${project}`}>Documents</Link>}
        actions={
          <Link to={`/registry/trace?kind=document&id=${document.id}&direction=forward&${project}`}>
            What was made from it
          </Link>
        }
      >
        From {document.source_name}
        {document.folder && `, ${document.folder}`}
      </PageHeader>
      <div className="nx-row">
        <DocumentStateLabel state={document.state} />
        {wanted.version !== null && <span>Version {wanted.version}</span>}
      </div>
      {document.state_reason && (
        <Notice tone="warn" title={document.state_reason}>
          {document.state_next_step}
        </Notice>
      )}
      <Load
        state={state}
        loadingLabel={`Loading page ${formatNumber(number)}`}
        isEmpty={(page) => page.page_count === 0}
        whenEmpty={<EmptyState title="This document has no text" />}
      >
        {(page) => (
          <OnePage
            document={document}
            page={page}
            chosen={page.passages.filter((passage) => isWanted(passage, wanted))}
            goTo={goTo}
            onChoose={(passage) =>
              show({ page: String(page.number), passage: passage.id, start: null, end: null })
            }
          />
        )}
      </Load>
    </div>
  );
}

function OnePage(props: {
  document: Document;
  page: DocumentPage;
  chosen: readonly Passage[];
  goTo: (page: number) => void;
  onChoose: (passage: Passage) => void;
}) {
  const { document, page, chosen, goTo, onChoose } = props;
  const [size, setSize] = useState('100');
  // HTML, Word and similar files have no pages, so there is nothing to put beside the text.
  const hasPlaces = page.passages.some(({ positions }) => positions.some(({ box }) => box));
  const hasPicture = hasPlaces || page.width > 0;
  const text = (
    <Card title={page.page_count > 1 ? `Text of page ${formatNumber(page.number)}` : 'Text'}>
      <Passages page={page} chosen={chosen} onChoose={hasPlaces ? onChoose : null} goTo={goTo} />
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
