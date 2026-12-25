import { unwrap } from '@nexgile/api-client';
import { Button, Card, ErrorState, plural, useRequest } from '@nexgile/ui';
import { engine } from '../../../app/engine';
import { useOne } from '../useOne';
import { decide, type Entry, entryText, StateLabel } from './words';

/** Links that go round in a circle, such as "A is a part of B, and B is a part of A". */
export function Loops({ projectId, onChanged }: { projectId: string; onChanged: () => void }) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/map/loops', {
          params: { query: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  const { busy, problem, run } = useOne(onChanged);
  if (state.status === 'error') {
    return <ErrorState problem={state.problem} onRetry={state.reload} compact />;
  }
  if (state.status !== 'ready' || state.data.length === 0) return null;
  const loops = state.data;
  const reject = (link: Entry) =>
    run(link.id, () => decide(projectId, [link.id], 'rejected'), 'The link is rejected.');
  return (
    <Card title="Errors to solve">
      <p>
        {plural(loops.length, 'group of links goes', 'groups of links go')} round in a circle.
        Reject the link that is wrong. Until then, none of them can be confirmed.
      </p>
      {problem && <ErrorState problem={problem} compact />}
      <ol className="cur-plain" aria-label="Circles">
        {loops.map((loop) => (
          <li key={loop.map((link) => link.id).join(' ')} className="cur-copy">
            <ul className="cur-plain">
              {loop.map((link) => (
                <li key={link.id} className="cur-step">
                  <span>
                    {entryText(link)} <StateLabel state={link.state} />
                  </span>
                  <Button
                    size="small"
                    busy={busy === link.id}
                    aria-label={`Reject: ${entryText(link)}`}
                    onClick={() => void reject(link)}
                  >
                    Reject this link
                  </Button>
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ol>
    </Card>
  );
}
