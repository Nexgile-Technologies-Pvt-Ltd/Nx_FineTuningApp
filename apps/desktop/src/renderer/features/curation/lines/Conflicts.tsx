import { unwrap } from '@nexgile/api-client';
import { Button, Card, EmptyState, ErrorState, Load, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { useOne } from '../useOne';
import { BASE, type Conflict, type Line } from './words';

const AT_ONCE = 20;
const MOST = 200;

/** Pairs about the same term whose answers cannot both be right. */
export function Conflicts({ line, onChanged }: { line: Line; onChanged: () => void }) {
  const [most, setMost] = useState(AT_ONCE);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET(`${BASE}/conflicts`, {
          params: { path: { line_id: line.line_id }, query: { limit: Math.min(most, MOST) } },
          signal,
        }),
      ),
    [line.line_id, most],
  );
  const { busy, problem, run } = useOne(() => {
    if (state.status === 'ready') state.reload();
    onChanged();
  });
  const keep = (it: Conflict) =>
    run(
      it.id,
      () =>
        unwrap(
          engine.POST(`${BASE}/conflicts/{conflict_id}/both-right`, {
            params: { path: { line_id: line.line_id, conflict_id: it.id } },
          }),
        ),
      'Both answers stay. The app does not show these two again.',
    );
  return (
    <Card title="Answers that contradict each other">
      <p>
        A model compared the answers about the same term. In our test with 40 made-up answers and a
        small model, it found 6 of 8 contradictions, and 3 of its 9 findings were wrong. So read
        both answers. A model that learns from both cannot know which one is right.
      </p>
      {problem && <ErrorState problem={problem} compact />}
      <Load state={state} loadingLabel="Loading the answers">
        {({ items, next_cursor }) =>
          items.length === 0 ? (
            <EmptyState title="The model found no contradiction" />
          ) : (
            <>
              <ul className="cur-plain" aria-label="Contradictions">
                {items.map((it) => (
                  <li key={it.id} className="cur-copy">
                    <div className="cur-copy-head">
                      <strong>{it.term}</strong>
                      <span className="cur-put">
                        <Link to={`/datasets/versions/${it.dataset_version_id}`}>
                          Correct it in the dataset
                        </Link>
                        <Button size="small" busy={busy === it.id} onClick={() => void keep(it)}>
                          Both are right
                        </Button>
                      </span>
                    </div>
                    <div className="cur-two">
                      <Answer row={it.first} />
                      <Answer row={it.second} />
                    </div>
                  </li>
                ))}
              </ul>
              {next_cursor && most < MOST && (
                <Button onClick={() => setMost((now) => now + AT_ONCE)}>Show more</Button>
              )}
            </>
          )
        }
      </Load>
    </Card>
  );
}

function Answer({ row }: { row: Conflict['first'] }) {
  if (!row) return <p>This pair has changed since. Compare the answers again.</p>;
  return (
    <div>
      <p>
        <strong>{row.question}</strong>
      </p>
      <p>{row.answer}</p>
      {row.documents.length > 0 && <p className="cur-type">From {row.documents.join(', ')}</p>}
    </div>
  );
}
