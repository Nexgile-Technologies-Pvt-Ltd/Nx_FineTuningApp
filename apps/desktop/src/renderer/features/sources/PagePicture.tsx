import type { Schemas } from '@nexgile/api-client';
import { unwrap } from '@nexgile/api-client';
import { Card, EmptyState, ErrorState, LoadingState, useRequest } from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';

type Passage = Schemas['DocumentPage']['passages'][number];

/** Enough for 200 % on a sharp screen, and the engine draws it in a moment. */
const PIXELS = 1600;
const percent = (part: number) => `${(part * 100).toFixed(3)}%`;

/** The page as a reader sees it, with a place for each passage. */
export function PagePicture(props: {
  document: Schemas['Document'];
  page: Schemas['DocumentPage'];
  chosen: readonly Passage[];
  onChoose: (passage: Passage) => void;
  zoom: number;
}) {
  const { document, page, chosen, onChoose, zoom } = props;
  const state = usePicture(page.document_id, page.version, page.number);
  const picture = state.status === 'ready' ? state.data : null;
  const address = useObjectUrl(picture);
  const first = useRef<HTMLButtonElement>(null);
  const firstId = chosen[0]?.id;
  useEffect(() => {
    if (firstId) first.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [firstId]);

  // A slide has places but no picture, so its text stands at its places instead.
  const isOutline = state.status === 'ready' && picture === null;
  const places = page.passages.flatMap((passage) =>
    passage.positions
      .filter((position) => position.page === page.number)
      .flatMap(({ box, start, end }) => (box ? [{ passage, box, key: `${start}-${end}` }] : [])),
  );
  return (
    <section className="nx-stack" aria-label={`Page ${page.number}`}>
      {state.status === 'loading' && <LoadingState label="Drawing the page" since={state.since} />}
      {state.status === 'error' && (
        <ErrorState problem={state.problem} onRetry={state.reload} compact />
      )}
      {isOutline && (
        <p>The app cannot draw this type of file. You see where each text stands on the page.</p>
      )}
      <div className="sources-paper-frame">
        <div
          className="sources-paper"
          style={{ width: `${zoom}%`, aspectRatio: `${page.width} / ${page.height}` }}
        >
          {address && <img src={address} alt={`Page ${page.number} of ${document.name}`} />}
          {places.map(({ passage, box, key }) => {
            const isChosen = chosen.some(({ id }) => id === passage.id);
            return (
              // The list of passages does the same with the keyboard and a screen reader.
              <button
                key={`${passage.id}-${key}`}
                ref={passage.id === firstId ? first : undefined}
                type="button"
                className="sources-place"
                data-chosen={isChosen || undefined}
                tabIndex={-1}
                aria-hidden="true"
                title={`Passage ${passage.index + 1}`}
                onClick={() => onChoose(passage)}
                style={{
                  left: percent(box.left),
                  top: percent(box.top),
                  width: percent(box.right - box.left),
                  height: percent(box.bottom - box.top),
                }}
              >
                {isOutline && <span dir="auto">{passage.text}</span>}
              </button>
            );
          })}
        </div>
      </div>
    </section>
  );
}

function usePicture(documentId: string, version: number, page: number) {
  return useRequest(
    async (signal) => {
      const answer = await unwrap(
        engine.GET('/api/v1/sources/documents/{document_id}/pages/{number}/image', {
          params: {
            path: { document_id: documentId, number: page },
            query: { version, width: PIXELS },
          },
          parseAs: 'blob',
          signal,
        }),
      );
      // An empty answer means that this type of file has no picture, for example slides.
      const picture = answer as Blob | undefined;
      return picture?.size ? picture : null;
    },
    [documentId, version, page],
  );
}

/** For a document that could not be read: what a person sees when they open the file. */
export function FirstPage({ document }: { document: Schemas['Document'] }) {
  const state = usePicture(document.id, document.version, 1);
  const address = useObjectUrl(state.status === 'ready' ? state.data : null);
  if (state.status === 'loading') return <LoadingState label="Drawing the first page" />;
  if (!address) {
    return (
      <EmptyState title="This document has no text">
        The app cannot show a picture of it either. Open the file at its source.
      </EmptyState>
    );
  }
  return (
    <Card title="First page">
      <p>The app has no text of this document. This is its first page.</p>
      <img className="sources-first-page" src={address} alt={`Page 1 of ${document.name}`} />
    </Card>
  );
}

/** The first page of a file that is held back, when its type has a picture. */
export function FirstPicture(props: { documentId: string; version: number; name: string }) {
  const { documentId, version, name } = props;
  const state = usePicture(documentId, version, 1);
  const address = useObjectUrl(state.status === 'ready' ? state.data : null);
  if (state.status === 'loading') return <LoadingState label="Drawing the first page" />;
  if (!address) return <p>The app cannot show a picture of this file. Save it to look at it.</p>;
  return <img className="sources-first-page" src={address} alt={`Page 1 of ${name}`} />;
}

function useObjectUrl(content: Blob | null): string | null {
  const [address, setAddress] = useState<string | null>(null);
  useEffect(() => {
    if (!content) {
      setAddress(null);
      return;
    }
    const made = URL.createObjectURL(content);
    setAddress(made);
    return () => URL.revokeObjectURL(made);
  }, [content]);
  return address;
}
