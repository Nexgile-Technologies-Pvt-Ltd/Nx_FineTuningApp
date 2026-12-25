/** What the engine found in a file, before anything is stored. */
import { KeyValueList, Notice, plural } from '@nexgile/ui';
import type { ImportCheck } from './data';

export function ImportSummary({ check }: { check: ImportCheck }) {
  const slices = Object.entries(check.slices);
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Cases', value: check.cases },
          {
            label: 'Categories',
            value: slices.map(([name, count]) => `${name} (${count})`).join(', ') || 'None',
          },
          { label: 'Critical', value: check.critical },
          { label: 'Marked as blind', value: check.blind },
        ]}
      />
      {check.without_category > 0 && (
        <Notice tone="warn">
          {plural(check.without_category, 'case has', 'cases have')} no category. They are kept
          under “not assigned”.
        </Notice>
      )}
      {check.without_reference > 0 && (
        <Notice tone="warn">
          {plural(check.without_reference, 'case has', 'cases have')} no right answer. Only a model
          or a person can check those.
        </Notice>
      )}
      {check.problem_count > 0 && (
        <Notice tone="bad" title={`${plural(check.problem_count, 'line', 'lines')} cannot be read`}>
          <ul>
            {check.problems.slice(0, 10).map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </Notice>
      )}
    </div>
  );
}
