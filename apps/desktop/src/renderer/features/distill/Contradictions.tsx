/** Answers of two teachers to nearly the same question that do not go together (DST-13). */
import { unwrap } from '@nexgile/api-client';
import { EmptyState, formatNumber, Load, Notice, useRequest } from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { AnswerItem, Run } from './data';

export function Contradictions({ run }: { run: Run }) {
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/distill/runs/{run_id}/answers/contradictions', {
          params: { path: { run_id: run.id } },
          signal,
        }),
      ),
    [run.id],
  );
  return (
    <Load
      state={found}
      loadingLabel="Loading the answers"
      isEmpty={(data) => data.items.length === 0}
      whenEmpty={
        <EmptyState title="There is no such pair any more">
          One answer of each pair was taken out since.
        </EmptyState>
      }
    >
      {({ count, items }) => (
        <div className="nx-stack">
          <Notice tone="info">
            Fixed rules found them: other numbers, yes and no, or another short answer to nearly the
            same question. The app does not know who is right. The student learned from both.
          </Notice>
          {items.length < count && (
            <p className="nx-hint">
              You see {formatNumber(items.length)} of {formatNumber(count)}.
            </p>
          )}
          <ol className="ds-prompts">
            {items.map((pair) => (
              <li key={`${pair.first.key} ${pair.second.key}`}>
                <One answer={pair.first} run={run} />
                <One answer={pair.second} run={run} />
              </li>
            ))}
          </ol>
        </div>
      )}
    </Load>
  );
}

function One({ answer, run }: { answer: AnswerItem; run: Run }) {
  const teacher = run.teachers.find((it) => it.id === answer.teacher_id);
  return (
    <div>
      <p dir="auto">
        <strong>{answer.prompt}</strong>
      </p>
      <p dir="auto">{answer.answer}</p>
      <div className="nx-hint">
        {teacher?.name ?? answer.teacher_id}, prompt {formatNumber(answer.number)}
      </div>
    </div>
  );
}
