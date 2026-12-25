/** Is tuning worth it for this model line? The answer first, then what it rests on. */
import { unwrap } from '@nexgile/api-client';
import { Load, Notice, PageHeader, Refusal, type Tab, Tabs, useRequest } from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { EstimateTab } from './estimate/EstimateTab';
import { OptionsTab } from './options/OptionsTab';
import { Overrides, OverruleButton } from './Overrides';
import { type Line, WithLine } from './WithLine';
import './fit.css';

export function FitScreen(props: ScreenProps) {
  return (
    <div className="nx-stack">
      <PageHeader title="Fit check">
        Whether tuning a model is worth it for one task, before anybody pays for a run.
      </PageHeader>
      <WithLine screen={props}>{(line) => <FitOfLine key={line.id} line={line} />}</WithLine>
    </div>
  );
}

function FitOfLine({ line }: { line: Line }) {
  const [round, setRound] = useState(0);
  const changed = useCallback(() => setRound((old) => old + 1), []);
  const [query, setQuery] = useSearchParams();
  const part: Part = query.get('part') === 'cost' ? 'cost' : 'options';
  const open = (next: Part) => {
    const changedQuery = new URLSearchParams(query);
    changedQuery.set('part', next);
    setQuery(changedQuery, { replace: true });
  };
  return (
    <div className="nx-stack">
      <Answer line={line} round={round} onChanged={changed} />
      <Overrides lineId={line.id} round={round} onChanged={changed} />
      <Tabs<Part> label="Parts of the fit check" tabs={PARTS} active={part} onChange={open}>
        {part === 'options' ? (
          <OptionsTab line={line} onChanged={changed} />
        ) : (
          <EstimateTab line={line} onSaved={changed} />
        )}
      </Tabs>
    </div>
  );
}

/** The cheaper options come first, as they do in the rule: nobody tunes before they are tested. */
type Part = 'options' | 'cost';
const PARTS: ReadonlyArray<Tab<Part>> = [
  { id: 'options', label: 'Cheaper options' },
  { id: 'cost', label: 'Cost and payback' },
];

const RULES: Record<string, string> = {
  no_estimate: 'A run starts only after somebody has worked out what it costs and saves.',
  saving_unknown: 'A run starts only when its saving is known.',
  saving_uncertain: 'A run starts only when the expected case shows a saving.',
  no_saving: 'A run starts only when it saves more than it costs.',
  override_ended: 'An override counts only until its last day.',
};

function Answer(props: { line: Line; round: number; onChanged: () => void }) {
  const { line, round, onChanged } = props;
  const start = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/fit/start-check', { params: { query: { line_id: line.id } }, signal }),
      ),
    [line.id, round],
  );
  return (
    <Load state={start} loadingLabel="Checking whether a run may start">
      {(found) =>
        found.allowed ? (
          <Notice
            tone={found.code === 'overruled' ? 'warn' : 'good'}
            title={
              found.code === 'overruled'
                ? 'A run may start, because somebody overruled the “no”'
                : 'A run may start'
            }
          >
            {[found.reason, ...found.notes].join(' ')}
          </Notice>
        ) : (
          <Refusal
            title="No run may start for this model line"
            rule={RULES[found.code] ?? 'A run starts only when the fit check says yes.'}
            because={[found.reason, ...found.notes].join(' ')}
            nextStep={found.next_step}
            action={
              found.estimate_id && !line.is_archived ? (
                <OverruleButton lineId={line.id} onDone={onChanged} />
              ) : undefined
            }
          />
        )
      }
    </Load>
  );
}
