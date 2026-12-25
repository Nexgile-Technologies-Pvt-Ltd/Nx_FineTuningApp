/** The first prompts of a set, to see that the right ones were added. */
import { unwrap } from '@nexgile/api-client';
import { formatNumber, Load, Notice, useRequest } from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { PromptSet } from './data';
import { leftOutWords, promptsInWords } from './words';

const SHOWN = 20;

export function PromptsView({ set }: { set: PromptSet }) {
  const prompts = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/distill/prompt-sets/{set_id}/prompts', {
          params: { path: { set_id: set.id }, query: { limit: SHOWN } },
          signal,
        }),
      ),
    [set.id],
  );
  return (
    <div className="nx-stack">
      <p>
        {promptsInWords(set.count)}. {leftOutWords(set)}
        {set.count > SHOWN && ` You see the first ${SHOWN}.`}
      </p>
      {set.problems.length > 0 && (
        <Notice tone="warn" title="Some lines could not be read">
          {set.problems.join(' ')}
        </Notice>
      )}
      <Load state={prompts} loadingLabel="Loading prompts">
        {(data) => (
          <ol className="ds-prompts">
            {data.map((prompt) => (
              <li key={prompt.number}>
                <div className="nx-hint">
                  Prompt {formatNumber(prompt.number)}
                  {prompt.category && `, ${prompt.category}`}
                  {prompt.documents.length > 0 && `, from ${prompt.documents.join(', ')}`}
                </div>
                {prompt.messages.map((message, index) => (
                  <p key={index}>
                    {prompt.messages.length > 1 && <strong>{message.role}: </strong>}
                    {message.content}
                  </p>
                ))}
              </li>
            ))}
          </ol>
        )}
      </Load>
    </div>
  );
}
