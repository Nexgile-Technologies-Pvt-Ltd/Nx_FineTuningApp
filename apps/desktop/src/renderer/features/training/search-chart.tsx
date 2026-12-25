/** The loss of each trial against one of its settings (VIS-7). */
import { formatDuration, formatNumber, KeyValueList } from '@nexgile/ui';
import { defineChart } from '@nexgile/ui/charts';
import { Link } from 'react-router';
import type { SearchDetail } from './data';
import { fieldName, settingValue } from './words';

export interface TrialsBy {
  search: SearchDetail;
  /** The setting on the first axis. */
  field: string;
}

const four = (value: number) => formatNumber(value, { maximumFractionDigits: 4 });

/** Trials with a loss, in the order of the setting. */
const known = ({ search, field }: TrialsBy) =>
  search.table
    .flatMap((trial) => (trial.loss === null ? [] : [{ trial, loss: trial.loss }]))
    .sort((a, b) => Number(a.trial.values[field]) - Number(b.trial.values[field]));

export const trialsChart = defineChart<TrialsBy>({
  id: 'search-trials',
  question: 'Which value of this setting works best?',
  headline: (data) => {
    const { search, field } = data;
    const best = known(data).find(({ trial }) => trial.run_id === search.best_run_id);
    if (!best) return { finding: 'No trial has a loss yet', action: null, tone: 'info' };
    return {
      finding: `The best trial has a validation loss of ${four(best.loss)}. ${fieldName(field)}: ${settingValue(field, best.trial.values[field])}`,
      action: null,
      tone: search.spread?.could_be_chance ? 'info' : 'good',
    };
  },
  source: (data) => ({
    name: `Trials of “${data.search.name}”, checked with validation rows only`,
    datasetVersion: data.search.dataset_names.at(-1) ?? null,
    timeRange: {
      from: data.search.created_at,
      to: data.search.ended_at ?? new Date().toISOString(),
    },
    sampleSize: known(data).length,
    unit: ['trial', 'trials'],
    madeUp: data.search.sample,
  }),
  plot: (data) => ({
    kind: 'scatter',
    x: {
      label: fieldName(data.field),
      kind: 'number',
      format: (value) => settingValue(data.field, Number(value.toPrecision(3))),
    },
    y: { label: 'Lowest validation loss', kind: 'number', format: four, scale: 'linear' },
    series: [
      {
        id: 'trials',
        name: 'Trials',
        marks: known(data).map(({ trial, loss }) => {
          const isBest = trial.run_id === data.search.best_run_id;
          return {
            id: trial.run_id,
            x: Number(trial.values[data.field]),
            y: loss,
            name: `Trial ${trial.number}`,
            ...(isBest && { tone: 'good' as const, note: 'best' }),
            ...(trial.weak && { tone: 'muted' as const, note: 'ended early' }),
          };
        }),
      },
    ],
  }),
  behind: ({ mark }, { search }) => {
    const trial = search.table.find((it) => it.run_id === mark.id);
    if (!trial) return null;
    return (
      <div className="nx-stack">
        <KeyValueList
          items={[
            ...search.ranges.map(({ field }) => ({
              label: fieldName(field),
              value: settingValue(field, trial.values[field]),
            })),
            { label: 'Lowest validation loss', value: four(trial.loss ?? 0) },
            { label: 'Working time', value: formatDuration(trial.used_seconds) },
          ]}
        />
        <p>
          <Link to={`/training/runs/${trial.run_id}`}>Open trial {trial.number}</Link>
        </p>
      </div>
    );
  },
});
