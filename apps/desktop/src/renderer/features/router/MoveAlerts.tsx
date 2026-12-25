/** What the app did by itself with a move, until a person has seen it (RTR-13). */
import { unwrap } from '@nexgile/api-client';
import { Button, ErrorState, formatDateTime, Notice, type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { Move } from './moves';

export function MoveAlerts(props: { moves: readonly Move[]; onSeen: () => void }) {
  return props.moves
    .filter((move) => move.alert !== null)
    .map((move) => <One key={move.id} move={move} onSeen={props.onSeen} />);
}

function One({ move, onSeen }: { move: Move; onSeen: () => void }) {
  const [problem, setProblem] = useState<Problem | null>(null);
  async function seen() {
    setProblem(null);
    try {
      const params = { path: { rollout_id: move.id } };
      await unwrap(engine.POST('/api/v1/router/rollouts/{rollout_id}/seen', { params }));
      onSeen();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }
  return (
    <Notice
      tone="bad"
      title={`The app acted on the move of “${move.task}”.`}
      action={<Button onClick={seen}>I have seen it</Button>}
    >
      <p>{move.alert}</p>
      <p className="nx-hint">{formatDateTime(move.alert_at)}</p>
      {problem && <ErrorState problem={problem} compact />}
    </Notice>
  );
}
