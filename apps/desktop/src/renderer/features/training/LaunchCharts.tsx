/** The same chart for each candidate of a launch, side by side. */
import { formatDateTime, LoadingState, Notice, RadioField } from '@nexgile/ui';
import { Chart } from '@nexgile/ui/charts';
import { useMemo, useState } from 'react';
import { lossChart } from './charts';
import { type Run, stagesOf, useRunEvents } from './data';
import type { Measures } from './measured-charts';
import {
  GpuUsePanel,
  NotAvailable,
  noStep,
  MemoryPanel,
  SpeedPanel,
  SpendPanel,
  stageOf,
  useMeasures,
} from './RunCharts';
import './run-charts.css';

const KINDS = [
  { value: 'loss', label: 'Loss' },
  { value: 'memory', label: 'Memory' },
  { value: 'use', label: 'GPU use' },
  { value: 'speed', label: 'Speed' },
  { value: 'spend', label: 'Spend' },
] as const;
type Kind = (typeof KINDS)[number]['value'];

export function LaunchCharts({ runs }: { runs: readonly Run[] }) {
  const [kind, setKind] = useState<Kind>('loss');
  const models = new Set(runs.map((run) => run.model_id));
  return (
    <section className="nx-stack" aria-label="Charts of the candidates">
      <RadioField<Kind>
        label="Show for each candidate"
        inline
        value={kind}
        onChange={setKind}
        options={KINDS}
      />
      {kind === 'loss' && models.size > 1 && (
        <Notice tone="info" title="Do not compare the loss of different base models">
          Each model cuts text into its own tokens, so their numbers mean different things. The
          tests say which candidate is better.
        </Notice>
      )}
      <ul className="run-charts candidates" aria-label="Candidates">
        {runs.map((run) => (
          <li key={run.id} className="nx-stack">
            <Candidate run={run} kind={kind} />
          </li>
        ))}
      </ul>
    </section>
  );
}

function Candidate({ run, kind }: { run: Run; kind: Kind }) {
  const live = useRunEvents(run.id);
  const stages = useMemo(() => stagesOf(live.events), [live.events]);
  const measures = useMeasures(run, live.events, stages);
  return (
    <>
      <h3>{run.name.includes(run.model_name) ? run.name : `${run.model_name}: ${run.name}`}</h3>
      {live.problem && live.readAt !== null && (
        <p className="nx-hint">
          The connection is lost. These are the values of{' '}
          {formatDateTime(live.readAt, { seconds: true })}.
        </p>
      )}
      {live.readAt === null && !live.problem ? (
        <LoadingState label="Loading the values" />
      ) : (
        <Picture kind={kind} measures={measures} />
      )}
    </>
  );
}

function Picture({ kind, measures }: { kind: Kind; measures: Measures }) {
  switch (kind) {
    case 'memory':
      return <MemoryPanel measures={measures} />;
    case 'use':
      return <GpuUsePanel measures={measures} />;
    case 'speed':
      return <SpeedPanel measures={measures} />;
    case 'spend':
      return <SpendPanel measures={measures} />;
    case 'loss':
      return <Loss measures={measures} />;
  }
}

function Loss({ measures }: { measures: Measures }) {
  const { run, stages, pauses } = measures;
  // The last part of a run with several parts is the one that counts.
  const last = stages.findLast((values) => values.steps.length > 0);
  const data = useMemo(() => (last ? stageOf(run, last, pauses) : null), [run, last, pauses]);
  if (data) return <Chart chart={lossChart} data={data} />;
  return (
    <NotAvailable title="Loss">{noStep(measures, 'It is measured with each step.')}</NotAvailable>
  );
}
