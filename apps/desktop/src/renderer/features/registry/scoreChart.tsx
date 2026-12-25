/** How good the version was in its newest test, with the interval of each score. */
import { formatDateTime, formatNumber, formatShare, KeyValueList } from '@nexgile/ui';
import { defineChart } from '@nexgile/ui/charts';
import { Link } from 'react-router';
import { type Score, scoreWords, type VersionDetail } from './words';

/** The scores against the source documents, of the newest test. The other two stay in the table. */
export function newestScores(version: VersionDetail): Score[] {
  const scores = version.scores.filter((it) => it.against === 'source_truth');
  const newest = scores.reduce<Score | undefined>(
    (best, it) => (best && best.measured_at >= it.measured_at ? best : it),
    undefined,
  );
  return scores.filter((it) => it.evaluation_id === newest?.evaluation_id);
}

const nameOf = (score: Score) => score.slice_name ?? 'All cases';

export const scoreChart = defineChart<VersionDetail>({
  id: 'version-scores',
  question: 'How good is this version, and how sure is that?',
  headline: (version) => {
    const scores = newestScores(version);
    const all = scores.find((it) => it.slice_name === null);
    const weak = scores
      .filter((it) => it.slice_name !== null && all && it.high < all.value)
      .sort((a, b) => a.value - b.value)[0];
    if (weak)
      return {
        finding: `“${nameOf(weak)}” is weaker than the rest: ${scoreWords(weak)}`,
        action: 'Add training rows for it, then train again.',
        tone: 'warn',
      };
    const shown = all ?? scores[0];
    return {
      finding: shown
        ? `${formatShare(shown.value)} of ${formatNumber(shown.cases)} cases are right. The true share is likely between ${formatShare(shown.low)} and ${formatShare(shown.high)}`
        : 'There is no score yet',
      action: null,
      tone: 'info',
    };
  },
  source: (version) => {
    const scores = newestScores(version);
    const at = scores[0]?.measured_at;
    return {
      name: `Test of ${version.line_name}, ${version.name}, against the source documents`,
      datasetVersion: scores[0] ? `Test set ${scores[0].test_set_version_id}` : null,
      timeRange: at ? { from: at, to: at } : null,
      sampleSize: Math.max(0, ...scores.map((it) => it.cases)),
      unit: ['case', 'cases'],
      madeUp: version.settings.sample === true,
    };
  },
  plot: (version) => ({
    kind: 'interval',
    horizontal: true,
    x: { label: 'Part of the test set', kind: 'category' },
    y: { label: 'Share of right answers', kind: 'number', format: formatShare, domain: [0, 1] },
    series: [
      {
        id: 'score',
        name: 'Score',
        marks: newestScores(version).map((it) => ({
          x: nameOf(it),
          y: it.value,
          low: it.low,
          high: it.high,
          count: it.cases,
        })),
      },
    ],
  }),
  behind: ({ index }, version) => {
    const score = newestScores(version)[index];
    return (
      score && (
        <KeyValueList
          items={[
            { label: 'Score with its interval', value: scoreWords(score) },
            { label: 'Cases', value: formatNumber(score.cases) },
            { label: 'Measured', value: formatDateTime(score.measured_at) },
            {
              label: 'Test run',
              value: <Link to={`/evaluation/runs/${score.evaluation_id}`}>Open the test run</Link>,
            },
          ]}
        />
      )
    );
  },
});
