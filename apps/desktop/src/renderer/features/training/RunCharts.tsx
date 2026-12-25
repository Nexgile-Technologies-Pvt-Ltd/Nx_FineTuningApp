/** All charts of one run, while it works and after it has ended (VIS-3, VIS-7, VIS-8). */
import { Card, formatDuration, plural } from '@nexgile/ui';
import { Chart } from '@nexgile/ui/charts';
import { type ReactNode, useMemo } from 'react';
import { Link } from 'react-router';
import {
  gradientChart,
  learningRateChart,
  lossChart,
  marginChart,
  type StageOfRun,
} from './charts';
import { ENDED, type Event, type Run, type StageValues } from './data';
import {
  gpuUseChart,
  hasGpuUse,
  hasMemory,
  hasSpend,
  type Measures,
  memoryChart,
  speedChart,
  spendChart,
} from './measured-charts';
import { type Pause, pausesOf, plannedFor } from './measures';
import { hasTools, toolChart } from './agents';
import { lengthChart, rewardChart } from './reinforcement';
import './run-charts.css';

export function useMeasures(
  run: Run,
  events: readonly Event[],
  stages: readonly StageValues[],
): Measures {
  return useMemo(
    () => ({ run, events, stages, pauses: pausesOf(events), planned: plannedFor(run) }),
    [run, events, stages],
  );
}

export function RunCharts(props: {
  run: Run;
  events: readonly Event[];
  stages: readonly StageValues[];
}) {
  const measures = useMeasures(props.run, props.events, props.stages);
  const { run, stages, pauses } = measures;
  return (
    <>
      {stages.map((values) => (
        <StageCharts
          key={values.stage}
          run={run}
          values={values}
          pauses={pauses}
          of={stages.length}
        />
      ))}
      <section className="nx-stack" aria-label="Memory, speed and spend">
        <Pauses pauses={pauses} />
        <div className="run-charts">
          <MemoryPanel measures={measures} />
          <GpuUsePanel measures={measures} />
          <SpeedPanel measures={measures} />
          <SpendPanel measures={measures} />
        </div>
      </section>
    </>
  );
}

function StageCharts(props: {
  run: Run;
  values: StageValues;
  pauses: readonly Pause[];
  of: number;
}) {
  const { run, values, pauses } = props;
  const data = useMemo(() => stageOf(run, values, pauses), [run, values, pauses]);
  if (values.steps.length === 0) return null;
  const has = (name: 'margin' | 'grad_norm') => values.steps.some((step) => step[name] != null);
  return (
    <section
      className="nx-stack"
      aria-label={props.of > 1 ? `Charts of part ${values.stage + 1}` : 'Charts'}
    >
      {props.of > 1 && <h2>Part {values.stage + 1}</h2>}
      {values.rewards.length > 0 ? (
        // Reinforcement tuning: the graders and the test score take the place of the loss.
        <>
          <Chart chart={rewardChart} data={data} />
          <Chart chart={lengthChart} data={data} />
          {hasTools(values) && <Chart chart={toolChart} data={data} />}
        </>
      ) : (
        <Chart chart={lossChart} data={data} />
      )}
      {has('margin') && <Chart chart={marginChart} data={data} />}
      <div className="run-charts">
        {has('grad_norm') && <Chart chart={gradientChart} data={data} />}
        <Chart chart={learningRateChart} data={data} />
      </div>
    </section>
  );
}

export function stageOf(run: Run, values: StageValues, pauses: readonly Pause[]): StageOfRun {
  return { run, values, pauses, datasetVersion: run.dataset_names[values.stage] ?? 'not known' };
}

function Pauses({ pauses }: { pauses: readonly Pause[] }) {
  if (pauses.length === 0) return null;
  const seconds = pauses.reduce((sum, pause) => sum + pause.seconds, 0);
  return (
    <p className="nx-hint">
      This run stood still {plural(pauses.length, 'time', 'times')}, for {formatDuration(seconds)}{' '}
      in all. These charts count working time only.
    </p>
  );
}

export function NotAvailable({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Card title={title}>
      <p>Not available. {children}</p>
    </Card>
  );
}

const hasSteps = ({ stages }: Measures) => stages.some((values) => values.steps.length > 0);

/** Why there is no value yet, or never will be. */
export const noStep = ({ run }: Measures, later: string) =>
  ENDED.has(run.state) ? 'The run ended before its first step.' : later;

export function MemoryPanel({ measures }: { measures: Measures }) {
  if (hasMemory(measures)) return <Chart chart={memoryChart} data={measures} />;
  return (
    <NotAvailable title="GPU memory">
      {hasSteps(measures)
        ? 'This computer does not report how much memory its GPU uses, or it trains without a GPU.'
        : noStep(measures, 'It is measured during the first steps.')}
    </NotAvailable>
  );
}

export function GpuUsePanel({ measures }: { measures: Measures }) {
  if (hasGpuUse(measures)) return <Chart chart={gpuUseChart} data={measures} />;
  return (
    <NotAvailable title="GPU use">
      {hasSteps(measures)
        ? 'This computer does not report how busy its GPU is, or it trains without a GPU.'
        : noStep(measures, 'It is measured with each step.')}
    </NotAvailable>
  );
}

export function SpeedPanel({ measures }: { measures: Measures }) {
  if (hasSteps(measures)) return <Chart chart={speedChart} data={measures} />;
  return (
    <NotAvailable title="Speed">{noStep(measures, 'It is measured with each step.')}</NotAvailable>
  );
}

export function SpendPanel({ measures }: { measures: Measures }) {
  const { planned } = measures;
  if (planned.pricePerHour === 0) {
    return (
      <Card title="Spend">
        <p>This run costs nothing: the price of its GPU is 0 an hour.</p>
      </Card>
    );
  }
  if (hasSpend(measures) && hasSteps(measures)) return <Chart chart={spendChart} data={measures} />;
  return (
    <NotAvailable title="Spend">
      {hasSpend(measures) ? (
        noStep(measures, 'It is counted from the first step on.')
      ) : (
        <>
          Nobody has entered a price for this GPU. <Link to="/pricing">Open the prices</Link>
        </>
      )}
    </NotAvailable>
  );
}
