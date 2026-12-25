/** What the forms for moves and shadows say about the models of a task. */
import { plural } from '@nexgile/ui';

/** For example “A”, “B” and 5 more. */
export function namesOf(models: { name: string }[]): string {
  const [first, second, ...more] = models.map((model) => `“${model.name}”`);
  if (more.length > 0) return `${first}, ${second} and ${more.length} more`;
  return second ? `${first} and ${second}` : (first ?? '');
}

export function ModelHint({
  refused,
}: {
  refused: { target_id: string; problem: string | null }[];
}) {
  if (refused.length === 0) return 'Only models that passed the tests of this task.';
  return (
    <details>
      <summary>{plural(refused.length, 'model is', 'models are')} not allowed. See why</summary>
      <ul>
        {refused.map((model) => (
          <li key={model.target_id}>{model.problem}</li>
        ))}
      </ul>
    </details>
  );
}
