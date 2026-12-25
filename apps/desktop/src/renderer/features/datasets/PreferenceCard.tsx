/** What the pairs of a version can teach a model, and what is wrong with them. */
import { unwrap } from '@nexgile/api-client';
import {
  Card,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  useRequest,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { Mistake, Version } from './api';
import { MISTAKE, WRITER } from './labels';

const MISTAKES = Object.keys(MISTAKE) as Mistake[];
const WRITERS = ['person', 'import', 'teacher'] as const;

export function PreferenceCard({ version }: { version: Version }) {
  const report = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/preferences', {
          params: { path: { version_id: version.id } },
          signal,
        }),
      ),
    // A run or an edit changes the numbers.
    [version.id, version.row_count, JSON.stringify(version.rows_by_check)],
  );
  return (
    <Card title="Can a model learn from the pairs?">
      <Load
        state={report}
        loadingLabel="Counting the pairs"
        isEmpty={(it) => it.pairs === 0 && it.over_limit === 0}
        whenEmpty={<p>This version has no pair of a better and a worse answer.</p>}
      >
        {(it) => (
          <div className="nx-stack">
            {it.problem && (
              <Notice tone="bad" title={it.problem}>
                {it.next_step} Until then, no training run starts with these pairs alone.
              </Notice>
            )}
            {it.warnings.map((warning) => (
              <Notice key={warning} tone="warn">
                {warning}
              </Notice>
            ))}
            <KeyValueList
              items={[
                { label: 'Pairs', value: formatNumber(it.pairs) },
                { label: 'Pairs to train on', value: formatNumber(it.to_train) },
                {
                  label: 'Average length, better answers',
                  value: `${formatNumber(Math.round(it.chosen_length))} characters`,
                },
                {
                  label: 'Average length, worse answers',
                  value: `${formatNumber(Math.round(it.rejected_length))} characters`,
                },
                ...(it.pairs > 0 && it.longer !== 0
                  ? [
                      {
                        label: 'Difference in length',
                        value: `The better ones are ${formatShare(Math.abs(it.longer))} ${it.longer > 0 ? 'longer' : 'shorter'}`,
                      },
                    ]
                  : []),
                ...WRITERS.filter((by) => it.chosen_by[by]).map((by) => ({
                  label: `Better answer written by ${WRITER[by]}`,
                  value: formatNumber(it.chosen_by[by] ?? 0),
                })),
                ...MISTAKES.filter((kind) => it.mistakes[kind]).map((kind) => ({
                  label: `Worse answer: ${MISTAKE[kind].toLowerCase()}`,
                  value: formatNumber(it.mistakes[kind] ?? 0),
                })),
                { label: 'Worse answers with harmful content', value: formatNumber(it.harmful) },
                { label: 'Not judged yet', value: formatNumber(it.not_judged) },
                {
                  label: `Left out, because a question has at most ${it.most_per_prompt} pairs`,
                  value: formatNumber(it.over_limit),
                },
              ]}
            />
            <p>Lengths count letters, digits and signs, and no spaces.</p>
          </div>
        )}
      </Load>
    </Card>
  );
}
