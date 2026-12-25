/** What a teacher made from a few passages, before the whole run. */
import { Notice } from '@nexgile/ui';
import type { Preview } from './api';
import { messageText } from './labels';

export function PreviewPassages({ preview }: { preview: Preview }) {
  return (
    <ol className="ds-trail" aria-label="Passages of the preview">
      {preview.passages.map((passage) => (
        <li key={passage.chunk_id} className="nx-stack">
          <strong>{[passage.document_name, passage.heading].filter(Boolean).join(', ')}</strong>
          <blockquote>
            <p className="ds-text" dir="auto">
              {passage.text}
            </p>
          </blockquote>
          {passage.failure && <Notice tone="bad">{passage.failure}</Notice>}
          {!passage.failure && passage.pairs.length === 0 && (
            <p>No question. The passage holds too little for one, and that is fine.</p>
          )}
          {passage.pairs.length > 0 && (
            <dl className="ds-pairs">
              {passage.pairs.map((messages) => (
                <div key={messages.map(messageText).join('\n')}>
                  <dt dir="auto">{messages[0] && messageText(messages[0])}</dt>
                  <dd dir="auto">{messages[1] && messageText(messages[1])}</dd>
                </div>
              ))}
            </dl>
          )}
        </li>
      ))}
    </ol>
  );
}
