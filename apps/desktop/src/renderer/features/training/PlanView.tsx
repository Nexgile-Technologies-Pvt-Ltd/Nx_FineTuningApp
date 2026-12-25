/** What would happen: order, memory, time and money for each candidate, before anything starts. */
import {
  Button,
  CodeView,
  Dialog,
  Form,
  formatMemory,
  KeyValueList,
  Notice,
  plural,
  Refusal,
  SampleDataNotice,
  SelectField,
  StatusLabel,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import type { Bits, OwnChoices } from './choices';
import { big, type CandidatePlan, type Plan } from './data';
import { costRange, downloadWords, timeRange, weightsWords } from './words';

/** `compute` says in words where a number comes from. */
const basis = (words: string) => (words === 'unknown' ? 'nothing to go by yet' : words);

function summary(plan: Plan): string {
  const ready = plan.candidates.filter((it) => it.can_start).length;
  if (ready === 0) return `No candidate can start on ${plan.target_name}.`;
  const how =
    ready === 1
      ? ''
      : plan.at_the_same_time === 1
        ? ', one after the other'
        : `, ${plan.at_the_same_time} at the same time`;
  return `${plural(ready, 'candidate', 'candidates')} on ${plan.target_name}${how}.`;
}

export function PlanView(props: {
  plan: Plan;
  own: Readonly<Record<string, OwnChoices>>;
  busy: boolean;
  /** The form has changed since, so these numbers belong to older choices. */
  outdated: boolean;
  onChangeOwn: (modelId: string, change: OwnChoices) => void;
}) {
  const { plan } = props;
  const [asking, setAsking] = useState<CandidatePlan | null>(null);
  const [reading, setReading] = useState<CandidatePlan | null>(null);
  return (
    <div className="nx-stack" aria-busy={props.busy || undefined}>
      {plan.sample && (
        <SampleDataNotice>
          The rows are made up. The result is no more than a test of the path.
        </SampleDataNotice>
      )}
      {props.outdated && (
        <Notice tone="warn" title="This plan belongs to your choices from before">
          Show the new plan to see the numbers for the choices you have now.
        </Notice>
      )}
      <p>
        {summary(plan)} From the first start to the last end:{' '}
        <strong>{timeRange(plan.low_seconds, plan.high_seconds)}</strong>.
      </p>
      {plan.blocked && (
        <Refusal
          {...refusalOf(plan.blocked.code)}
          because={plan.blocked.detail}
          nextStep={plan.blocked.next_step}
        />
      )}
      {plan.budget && (
        <Notice
          tone="warn"
          title={`The budget is enough for ${plan.budget.enough_for} of ${plan.budget.of} candidates`}
        >
          {plan.budget.detail} {plan.budget.next_step} The others stop with this reason when their
          turn comes.
        </Notice>
      )}
      {plan.warnings.map((warning) => (
        <Notice key={warning} tone="info">
          {warning}
        </Notice>
      ))}
      <ol className="tr-plan">
        {plan.candidates.map((candidate) => (
          <li key={`${candidate.model_id} ${candidate.weights_bits}`}>
            <Candidate
              candidate={candidate}
              reason={props.own[candidate.model_id]?.reason}
              onChangeOwn={(change) => props.onChangeOwn(candidate.model_id, change)}
              onOverride={() => setAsking(candidate)}
              onRead={() => setReading(candidate)}
            />
          </li>
        ))}
      </ol>
      <Dialog
        open={asking !== null}
        title={`Start ${asking?.model_name ?? ''} anyway?`}
        size="small"
        onClose={() => setAsking(null)}
      >
        {asking && (
          <OverrideForm
            onCancel={() => setAsking(null)}
            onSaved={(reason) => {
              setAsking(null);
              props.onChangeOwn(asking.model_id, { reason });
            }}
          />
        )}
      </Dialog>
      <Dialog
        open={reading !== null}
        title={`Run file of ${reading?.model_name ?? ''}`}
        size="large"
        onClose={() => setReading(null)}
      >
        {reading?.run_file && <CodeView label="Run file" text={reading.run_file} />}
      </Dialog>
    </div>
  );
}

function OverrideForm(props: { onSaved: (reason: string) => void; onCancel: () => void }) {
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({
      reason: reason.trim().length < 3 ? 'Say why, in a few words.' : null,
    }),
    onSubmit: ({ reason }) => props.onSaved(reason.trim()),
  });
  return (
    <Form form={form} submitLabel="Add to the plan" onCancel={props.onCancel}>
      <p>
        The estimate says that this model needs more memory than there is. The run will probably
        stop with “out of memory”. Your reason goes into the activity log.
      </p>
      <TextField label="Reason" maxLength={300} {...form.field('reason')} />
    </Form>
  );
}

function Candidate(props: {
  candidate: CandidatePlan;
  reason: string | undefined;
  onChangeOwn: (change: OwnChoices) => void;
  onOverride: () => void;
  onRead: () => void;
}) {
  const { candidate } = props;
  const [problem, ...more] = candidate.problems;
  const smaller = candidate.suggestion?.changes['precision.weights_bits'];
  const memory = big(candidate.memory_bytes);
  const limit = big(candidate.memory_limit_bytes);
  return (
    <section className="tr-candidate" aria-label={candidate.model_name}>
      <div className="tr-candidate-head">
        <h3>{candidate.model_name}</h3>
        {candidate.can_start ? (
          <StatusLabel tone={props.reason ? 'warn' : 'good'}>
            {props.reason
              ? 'Starts in spite of the estimate'
              : `Starts as number ${candidate.order}${candidate.must_download ? ', after its download' : ''}`}
          </StatusLabel>
        ) : (
          <StatusLabel tone="bad" icon="stateOff">
            Cannot start
          </StatusLabel>
        )}
      </div>
      {candidate.headline && <p>{candidate.headline}</p>}
      {problem && (
        <Refusal
          title={`${candidate.model_name} cannot start`}
          rule={
            problem.code === 'compute.does_not_fit'
              ? 'A run starts only when the estimate says that it fits into the memory.'
              : 'Everything that a run needs has to be ready before it starts.'
          }
          because={[problem, ...more].map((it) => it.detail).join(' ')}
          nextStep={problem.next_step}
          action={
            candidate.can_override || smaller !== undefined ? (
              <>
                {smaller !== undefined && (
                  <Button
                    size="small"
                    onClick={() => props.onChangeOwn({ bits: String(smaller) as Bits })}
                  >
                    Use {String(smaller)} bits
                  </Button>
                )}
                {candidate.can_override && (
                  <Button size="small" onClick={props.onOverride}>
                    Start it anyway
                  </Button>
                )}
              </>
            ) : undefined
          }
        />
      )}
      {candidate.warnings.map((warning) => (
        <Notice key={warning} tone="warn">
          {warning}
        </Notice>
      ))}
      <SelectField<Bits>
        label={`Weights of ${candidate.model_name}`}
        value={String(candidate.weights_bits) as Bits}
        onChange={(bits) => props.onChangeOwn({ bits })}
        options={candidate.weights.map((choice) => ({
          value: String(choice.bits) as Bits,
          label: weightsWords(choice),
          ...(choice.available ? {} : { blockedReason: choice.reason ?? 'Not available here.' }),
        }))}
      />
      <KeyValueList
        items={[
          {
            label: 'Memory',
            value:
              memory === null
                ? 'not known yet'
                : limit === null
                  ? formatMemory(memory)
                  : `${formatMemory(memory)} of ${formatMemory(limit)}`,
          },
          {
            label: 'Time',
            value: `${timeRange(candidate.low_seconds, candidate.high_seconds)} (${basis(candidate.time_basis)})`,
          },
          {
            label: 'Cost',
            value: `${costRange(candidate.cost_low_micros, candidate.cost_high_micros, candidate.currency)} (${basis(candidate.cost_basis)})`,
          },
          ...(candidate.must_download
            ? [{ label: 'Download first', value: downloadWords(candidate) }]
            : []),
        ]}
      />
      {candidate.memory.length > 0 && (
        <details className="tr-more">
          <summary>What the memory is for</summary>
          <KeyValueList
            items={candidate.memory.map((part) => ({
              label: part.label,
              value: `${formatMemory(big(part.bytes))}: ${part.formula}`,
            }))}
          />
        </details>
      )}
      {candidate.run_file && (
        <div>
          <Button size="small" variant="quiet" icon="document" onClick={props.onRead}>
            Show the run file
          </Button>
        </div>
      )}
    </section>
  );
}

/** What stops every candidate, and the rule behind it. */
function refusalOf(code: string): { title: string; rule: string } {
  if (code.startsWith('core.licence') || code === 'core.clock_wrong')
    return {
      title: 'No new training starts on this server',
      rule: 'A team server starts training only while its licence is valid. Models that are there go on answering.',
    };
  if (code === 'compute.pack_missing')
    return {
      title: 'The add-on pack for training is not installed',
      rule: 'Training on this computer runs with the programs of an add-on pack.',
    };
  return {
    title: 'This model line may not train now',
    rule: 'The fit check has to say that training is worth it, or a person has to overrule it.',
  };
}
