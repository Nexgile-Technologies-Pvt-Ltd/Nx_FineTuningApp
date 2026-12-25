/** Where the app looked for the answer to a question that no document should answer. */
import type { Schemas } from '@nexgile/api-client';
import { formatDateTime, Notice, plural } from '@nexgile/ui';

type Search = Schemas['DatasetSearch'];

const WHERE = ['document_name', 'heading'] as const;

export function Looked({ looked }: { looked: Search }) {
  const { closest } = looked;
  return (
    <div className="nx-stack">
      <p>
        Looked for in {plural(looked.passages, 'passage', 'passages')} of{' '}
        {plural(looked.documents, 'document', 'documents')}, {formatDateTime(looked.searched_at)}.
        The search goes by words, so a document in another language can be missed.
      </p>
      {closest.length === 0 ? (
        <Notice tone="info">No passage shares a word with this question.</Notice>
      ) : (
        <>
          <p>These passages are the closest ones:</p>
          <ol className="ds-trail" aria-label="Closest passages">
            {closest.map((place) => (
              <li key={place.chunk_id}>
                <figure className="ds-quote">
                  <blockquote dir="auto" className="ds-text">
                    {place.text ?? 'The text of this passage is gone.'}
                  </blockquote>
                  <figcaption>
                    {[...WHERE.map((it) => place[it]), place.page && `page ${place.page}`]
                      .filter(Boolean)
                      .join(', ')}
                  </figcaption>
                </figure>
              </li>
            ))}
          </ol>
        </>
      )}
    </div>
  );
}
