/** Quality against cost and against time, for all models that answered the same test (VIS-11). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  formatMoney,
  formatShare,
  KeyValueList,
  Load,
  SelectField,
  useRequest,
} from '@nexgile/ui';
import { type Against, Chart, type TradeOff, tradeOffsChart, whyLeftOut } from '@nexgile/ui/charts';
import { useMemo, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { milliseconds } from './release-words';
import type { Reference, Run, RunInfo } from './run-words';
import './charts.css';

/** The newest runs. Older ones of a model do not matter as soon as there is a newer one. */
const LOOK_AT = 200;

/** A reference brings its cost and time as soon as the engine sends them (asked on #16). */
type WithPerformance = Reference & { performance?: Schemas['Performance'] | null };

interface Option extends TradeOff {
  runId: string;
  passed: number;
}

/** Runs that answered exactly the same cases. */
export interface SameCases {
  key: string;
  name: string;
  runs: readonly RunInfo[];
}

const hasScore = ({ run }: RunInfo) =>
  // A run with the safety cases says nothing about right answers.
  run.state === 'succeeded' && run.score != null && run.against_base == null;

/** Another version of the test set, or the blind part, makes other cases. The newest come first. */
export function sameCases(runs: readonly RunInfo[]): SameCases[] {
  const found = new Map<string, SameCases & { runs: RunInfo[] }>();
  for (const info of runs.filter(hasScore)) {
    const { run } = info;
    const key = `${run.test_set_id}/${run.test_set_version}/${run.included_blind}`;
    const group = found.get(key);
    if (group) group.runs.push(info);
    else {
      found.set(key, {
        key,
        name: `${info.test_set_name}, version ${run.test_set_version}, ${run.included_blind ? 'with' : 'without'} the blind part`,
        runs: [info],
      });
    }
  }
  return [...found.values()];
}

const modelOf = ({ subject }: Run) =>
  JSON.stringify([
    subject.kind,
    subject.version_id ?? subject.model_id,
    subject.prompt,
    subject.passage_provider,
  ]);

function newestOfEach(runs: readonly RunInfo[]): Run[] {
  const found = new Map<string, Run>();
  // The list begins with the newest run.
  for (const { run } of runs) if (!found.has(modelOf(run))) found.set(modelOf(run), run);
  return [...found.values()];
}

function option(
  run: Run,
  name: string,
  score: Schemas['Score'],
  performance: Schemas['Performance'] | null | undefined,
  isReference: boolean,
): Option {
  return {
    id: isReference ? `${run.id}/${name}` : run.id,
    runId: run.id,
    name,
    isReference,
    cases: score.cases,
    passed: score.passed,
    rate: score.rate,
    low: score.interval?.low ?? null,
    high: score.interval?.high ?? null,
    costMicros: performance?.cost_per_1000_cases_micros ?? null,
    currency: performance?.currency ?? null,
    latencyMs: performance?.latency_p95_ms ?? null,
  };
}

/** Every model with its own run, and the references that have none. */
export function optionsOf(group: SameCases): Option[] {
  const options = newestOfEach(group.runs).flatMap((run) =>
    run.score ? [option(run, run.subject.label, run.score, run.performance, false)] : [],
  );
  for (const { run } of group.runs) {
    for (const side of [run.against_live, run.against_frontier]) {
      const reference = side as WithPerformance | null | undefined;
      if (!reference?.available || !reference.reference_score || !reference.label) continue;
      if (options.some((it) => it.name === reference.label)) continue;
      options.push(
        option(run, reference.label, reference.reference_score, reference.performance, true),
      );
    }
  }
  return options;
}

export function TradeOffs({ lineId }: { lineId: string }) {
  const runs = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/runs', {
          params: { query: { line_id: lineId, limit: LOOK_AT } },
          signal,
        }),
      ),
    [lineId],
  );
  return (
    <Load state={runs} loadingLabel="Loading the results">
      {({ items }) => <Comparison groups={sameCases(items)} />}
    </Load>
  );
}

function Comparison({ groups }: { groups: readonly SameCases[] }) {
  const [wanted, setWanted] = useState<string | null>(null);
  const [newest] = groups;
  const group = groups.find((it) => it.key === wanted) ?? newest;
  const options = useMemo(() => (group ? optionsOf(group) : []), [group]);
  if (!group || (options.length < 2 && groups.length < 2)) return null;
  const names = new Set(options.map((it) => it.name));
  const others = groups
    .filter((it) => it !== group)
    .flatMap((it) => newestOfEach(it.runs).map((run) => ({ name: run.subject.label, in: it.name })))
    .filter((it, at, all) => {
      const isFirst = all.findIndex((other) => other.name === it.name) === at;
      return isFirst && !names.has(it.name);
    });
  return (
    <section className="nx-stack" aria-label="Quality against cost and time">
      {groups.length > 1 && (
        <SelectField
          label="Compare the models that answered"
          value={group.key}
          onChange={setWanted}
          options={groups.map((it) => ({ value: it.key, label: it.name }))}
        />
      )}
      <div className="ev-charts">
        {(['cost', 'latency'] as const).map((against) => (
          <Picture key={against} against={against} group={group} options={options} />
        ))}
      </div>
      {others.length > 0 && (
        <div className="nx-hint">
          <p>
            Models that answered other cases cannot be compared with these. Test them again with the
            same version of the test set:
          </p>
          <ul>
            {others.map((it) => (
              <li key={it.name} dir="auto">
                {it.name}: {it.in}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

const TITLES: Record<Against, string> = {
  cost: 'Quality against cost',
  latency: 'Quality against time',
};

function Picture(props: { against: Against; group: SameCases; options: readonly Option[] }) {
  const { against, group, options } = props;
  const chart = useMemo(
    () => tradeOffsChart(against, (opened) => <Behind option={opened as Option} />),
    [against],
  );
  const data = useMemo(() => {
    const times = group.runs.flatMap(({ run }) => run.finished_at ?? []).sort();
    const [from, to] = [times[0], times.at(-1)];
    return {
      against,
      testSet: group.name,
      at: from && to ? { from, to } : null,
      madeUp: group.runs.some(({ run }) =>
        (run.warnings ?? []).some((warning) => warning.includes('made-up sample answers')),
      ),
      options,
    };
  }, [against, group, options]);
  const missing = options.flatMap((it) => {
    const why = whyLeftOut(it, data);
    return why === null ? [] : [{ name: it.name, why }];
  });
  const left = missing.length > 0 && (
    <ul className="nx-hint">
      {missing.map((it) => (
        <li key={it.name} dir="auto">
          “{it.name}” is not in the chart, because {it.why}.
        </li>
      ))}
    </ul>
  );
  if (options.length - missing.length < 2) {
    return (
      <Card title={TITLES[against]}>
        <p>There are not two models to compare yet.</p>
        {left}
      </Card>
    );
  }
  return (
    <div className="nx-stack">
      <Chart chart={chart} data={data} />
      {left}
    </div>
  );
}

function Behind({ option: it }: { option: Option }) {
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Model', value: it.name },
          { label: 'Score', value: `${formatShare(it.rate)}, ${it.passed} of ${it.cases} passed` },
          {
            label: 'The true share lies between',
            value:
              it.low === null || it.high === null
                ? 'Not known'
                : `${formatShare(it.low)} and ${formatShare(it.high)}`,
          },
          {
            label: 'Cost of 1,000 cases',
            value:
              it.costMicros === null || it.currency === null
                ? 'Not measured'
                : formatMoney(it.costMicros, it.currency),
          },
          {
            label: '95 of 100 answers took at most',
            value: it.latencyMs === null ? 'Not measured' : milliseconds(it.latencyMs),
          },
        ]}
      />
      <p>
        <Link to={`/evaluation/runs/${it.runId}`}>
          {it.isReference ? 'Open the run that compared with it' : 'Open the run'}
        </Link>
      </p>
    </div>
  );
}
