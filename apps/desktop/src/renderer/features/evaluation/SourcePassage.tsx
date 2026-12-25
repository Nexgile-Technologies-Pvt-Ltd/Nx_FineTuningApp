/** The stored source passage of a case, and the same place in the document it came from. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { Button, formatNumber, Load, Notice, SidePanel, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

export type Passage = Schemas['CaseText']['passages'][number];

export function SourcePassage({ passage }: { passage: Passage }) {
  const [open, setOpen] = useState(false);
  const place = [
    passage.document_name || 'Unknown document',
    passage.page ? `page ${passage.page}` : null,
    passage.heading,
  ].filter(Boolean);
  return (
    <section className="ev-passage" aria-label={`Source passage: ${place.join(', ')}`}>
      <blockquote className="ev-text" dir="auto">
        {passage.text || 'The text of this passage is not stored.'}
      </blockquote>
      <p className="nx-hint" dir="auto">
        {place.join(', ')}
      </p>
      {passage.document_id && (
        <p>
          <Button size="small" icon="document" onClick={() => setOpen(true)}>
            Show it in the document
          </Button>
        </p>
      )}
      <SidePanel
        open={open}
        title={passage.document_name || 'Document'}
        onClose={() => setOpen(false)}
      >
        <InDocument passage={passage} />
      </SidePanel>
    </section>
  );
}

/** What a document with several versions was called when the passage was taken from it. */
function versionOf(passage: Passage): { version: number } | Record<string, never> {
  const version = Number(passage.document_version);
  return Number.isInteger(version) && version > 0 ? { version } : {};
}

function InDocument({ passage }: { passage: Passage }) {
  const id = passage.document_id ?? '';
  const page = passage.page;
  // Its versions stay readable after somebody deleted the document where it came from.
  const document = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/documents/{document_id}', {
          params: { path: { document_id: id } },
          signal,
        }),
      ),
    [id],
  );
  const text = useRequest(
    async (signal) => {
      const query = versionOf(passage);
      const found = page
        ? await unwrap(
            engine.GET('/api/v1/sources/documents/{document_id}/pages/{number}', {
              params: { path: { document_id: id, number: page }, query },
              signal,
            }),
          )
        : await unwrap(
            engine.GET('/api/v1/sources/documents/{document_id}/text', {
              params: { path: { document_id: id }, query },
              signal,
            }),
          );
      return found.text;
    },
    [id, page, passage.document_version],
  );
  if (text.status === 'error') {
    return (
      <Notice tone="warn" title="The document cannot be opened now">
        <p>
          It was deleted, or the documents of this project cannot be read now. The passage was
          copied when the test case was made, so it is still here.
        </p>
        <blockquote className="ev-text" dir="auto">
          {passage.text}
        </blockquote>
      </Notice>
    );
  }
  return (
    <div className="nx-stack">
      {document.status === 'ready' && document.data.state === 'deleted' && (
        <Notice tone="warn" title="This document was deleted at its source.">
          This is the version that the case was made from.
        </Notice>
      )}
      <Load state={text} loadingLabel="Opening the document">
        {(whole) => <Marked whole={whole} passage={passage} />}
      </Load>
    </div>
  );
}

/** Called once, when the mark appears. jsdom has no scrolling. */
const showIt = (mark: HTMLElement | null) => mark?.scrollIntoView?.({ block: 'center' });

function Marked({ whole, passage }: { whole: string; passage: Passage }) {
  const place = findPassage(whole, passage.text);
  return (
    <div className="nx-stack">
      {passage.page && <p className="nx-hint">Page {formatNumber(passage.page)}</p>}
      {!place && (
        <Notice tone="info">
          The passage is not on this page in the same words. The document may have been read again
          since then.
        </Notice>
      )}
      <p className="ev-page" dir="auto">
        {place ? (
          <>
            {whole.slice(0, place.start)}
            <mark ref={showIt}>{whole.slice(place.start, place.end)}</mark>
            {whole.slice(place.end)}
          </>
        ) : (
          whole
        )}
      </p>
    </div>
  );
}

/** Where the passage stands, although lines may break at other places. */
export function findPassage(whole: string, passage: string): { start: number; end: number } | null {
  const words = passage.trim().split(/\s+/);
  if (words[0] === '') return null;
  const pattern = words.map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+');
  const found = new RegExp(pattern, 'u').exec(whole);
  return found ? { start: found.index, end: found.index + found[0].length } : null;
}
