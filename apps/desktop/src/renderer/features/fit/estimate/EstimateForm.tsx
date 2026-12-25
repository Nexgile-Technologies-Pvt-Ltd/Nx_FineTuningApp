/** Every number behind the estimate, with the result beside it while you type. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  ErrorState,
  Form,
  LoadingState,
  NumberField,
  type Problem,
  RadioField,
  SelectField,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useMemo, useState } from 'react';
import { engine } from '../../../app/engine';
import { labelOf } from '../prices';
import { BreakEven, type Rivals } from '../rivals/BreakEven';
import type { Line } from '../WithLine';
import { ResultView } from './ResultView';
import {
  type Inputs,
  type InputsToSend,
  OWN,
  pair,
  type Result,
  toInputs,
  toValues,
  validate,
  type Values,
} from './values';

const WAIT_MS = 300;

export function EstimateForm(props: {
  line: Line;
  start: Inputs;
  models: Schemas['PriceView'][];
  gpus: Schemas['PriceView'][];
  onSaved: () => void;
}) {
  const { line, start, models, gpus, onSaved } = props;
  const form = useForm<Values>({
    initial: useMemo(() => toValues(start), [start]),
    validate,
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/fit/estimates', {
          body: { line_id: line.id, inputs: toInputs(values, start, currencyOf(values)) },
        }),
      );
      onSaved();
    },
  });
  const { values } = form;
  function currencyOf(now: Values): string {
    const found = models.find((it) => pair(it.item, it.path) === now.replaces);
    return found?.currency ?? 'USD';
  }
  const currency = currencyOf(values);
  const isValid = Object.keys(validate(values)).length === 0;
  const preview = usePreview(line.id, isValid ? toInputs(values, start, currency) : null);

  return (
    <div className="fit-estimate">
      <Form
        form={form}
        submitLabel="Save estimate"
        blockedReason={line.is_archived ? 'This model line is archived. Restore it first.' : null}
      >
        <fieldset className="nx-fieldset nx-stack">
          <legend>The task today</legend>
          <SelectField<string>
            label="Model that the tuned one replaces"
            placeholder="Choose a model"
            {...form.field('replaces')}
            options={models.map((it) => ({ value: pair(it.item, it.path), label: labelOf(it) }))}
          />
          <NumberField
            label="Expected volume"
            optional
            unit="million tokens a month"
            hint="Input and output together. Leave it empty if you do not know it."
            {...form.field('volume')}
          />
          <NumberField
            label="Low volume"
            optional
            unit="million tokens a month"
            hint="Empty: 25% below the expected one."
            {...form.field('volumeLow')}
          />
          <NumberField
            label="High volume"
            optional
            unit="million tokens a month"
            hint="Empty: 25% above the expected one."
            {...form.field('volumeHigh')}
          />
          <NumberField
            label="Input tokens"
            unit="% of all tokens"
            hint="The rest is output."
            {...form.field('inputShare')}
          />
          <NumberField
            label="Input from the prompt cache"
            unit="% of the input"
            {...form.field('cachedShare')}
          />
          <NumberField
            label="Usual length of a prompt"
            optional
            unit="tokens"
            hint="Some models cost more for long prompts."
            {...form.field('typicalInput')}
          />
        </fieldset>
        <fieldset className="nx-fieldset nx-stack">
          <legend>GPUs for the tuned model</legend>
          <SelectField<string>
            label="GPU"
            placeholder="Choose a GPU"
            {...form.field('gpu')}
            options={[
              ...gpus.map((it) => ({ value: pair(it.item, it.path), label: labelOf(it) })),
              { value: OWN, label: 'A GPU that we own' },
            ]}
          />
          {values.gpu === OWN && (
            <NumberField
              label="Internal rate of the GPU"
              unit={`${currency} an hour`}
              hint="Enter 0 if it stands unused today. The estimate then says so."
              {...form.field('ownRate')}
            />
          )}
          <NumberField
            label="GPUs that run in any case"
            hint="Two, so that one can fail."
            {...form.field('gpus')}
          />
          <NumberField
            label="Speed of one GPU"
            optional
            unit="tokens a second"
            hint="Measure it with a model of this size. Without it, the app cannot say yes."
            {...form.field('speed')}
          />
          <TextField
            label="Where the speed comes from"
            optional
            {...form.field('speedNote')}
            maxLength={300}
          />
          <NumberField label="Busiest time" unit="times the average" {...form.field('peak')} />
          <NumberField
            label="Paid hours"
            unit="hours a month"
            hint="730 is the whole month, with idle hours."
            {...form.field('hours')}
          />
          <NumberField
            label="Other monthly cost"
            optional
            unit={`${currency} a month`}
            hint="For example storage or support."
            {...form.field('otherMonthly')}
          />
        </fieldset>
        <fieldset className="nx-fieldset nx-stack">
          <legend>One-time cost</legend>
          <NumberField label="Training runs until one is good enough" {...form.field('runs')} />
          <RadioField<Values['trainingFrom']>
            label="Cost of one run"
            inline
            {...form.field('trainingFrom')}
            options={[
              { value: 'typed', label: 'Enter it' },
              { value: 'calculated', label: 'Work it out from the model' },
            ]}
          />
          {values.trainingFrom === 'typed' ? (
            <>
              <NumberField
                label="Cost of one run, at least"
                optional
                unit={currency}
                {...form.field('low')}
              />
              <NumberField
                label="Cost of one run, at most"
                optional
                unit={currency}
                {...form.field('high')}
              />
              <TextField
                label="Where this cost comes from"
                optional
                {...form.field('note')}
                maxLength={300}
              />
            </>
          ) : (
            <BaseModel form={form} hasDataset={start.dataset_version_id !== null} />
          )}
          <NumberField
            label="Other one-time cost"
            optional
            unit={currency}
            hint="For example labelling, test cases or a teacher model."
            {...form.field('otherOnce')}
          />
          <NumberField label="It has to pay back in" unit="months" {...form.field('months')} />
        </fieldset>
      </Form>
      <section aria-label="Result" aria-live="polite" className="nx-stack">
        {!isValid && <p>Correct the marked numbers to see the result.</p>}
        {preview.problem && <ErrorState problem={preview.problem} compact />}
        {preview.result ? (
          <ResultView result={preview.result} months={Number(values.months) || start.months}>
            {preview.rivals && <BreakEven rivals={preview.rivals} />}
          </ResultView>
        ) : (
          !preview.problem && isValid && <LoadingState label="Working it out" />
        )}
      </section>
    </div>
  );
}

function BaseModel(props: { form: ReturnType<typeof useForm<Values>>; hasDataset: boolean }) {
  const { form, hasDataset } = props;
  const models = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models', { params: { query: { use: ['chat'] } }, signal }),
      ),
    [],
  );
  const known = models.status === 'ready' ? models.data : null;
  if (!hasDataset)
    return (
      <Card title="This model line has no frozen dataset yet">
        <p>The cost depends on the number of rows. Freeze a dataset first, or enter the cost.</p>
      </Card>
    );
  return (
    <>
      {models.status === 'error' && <ErrorState problem={models.problem} compact />}
      <SelectField<string>
        label="Base model"
        placeholder={known ? 'Choose a model' : 'Loading the models'}
        {...form.field('model')}
        options={(known?.items ?? [])
          .filter((it) => it.kind !== 'hosted' && it.parameters !== null)
          .map((it) => ({ value: it.id, label: it.name }))}
      />
      <NumberField label="Average length of a row" unit="tokens" {...form.field('averageTokens')} />
      <NumberField label="Passes over the dataset" {...form.field('epochs')} />
      <SelectField<Values['bits']>
        label="Precision of the weights"
        {...form.field('bits')}
        options={[
          { value: '16', label: '16 bits (LoRA)' },
          { value: '8', label: '8 bits (QLoRA)' },
          { value: '4', label: '4 bits (QLoRA)' },
        ]}
      />
    </>
  );
}

interface Preview {
  result: Result | null;
  rivals: Rivals | null;
  problem: Problem | null;
}

/** The result for these inputs. It keeps the last one until the next one is there. */
function usePreview(lineId: string, inputs: InputsToSend | null): Preview {
  const [state, setState] = useState<Preview>({ result: null, rivals: null, problem: null });
  const wanted = inputs === null ? null : JSON.stringify(inputs);
  useEffect(() => {
    if (wanted === null) return;
    const ended = new AbortController();
    const timer = setTimeout(async () => {
      const body = { line_id: lineId, inputs: JSON.parse(wanted) as InputsToSend };
      const { signal } = ended;
      try {
        const [estimate, rivals] = await Promise.all([
          unwrap(engine.POST('/api/v1/fit/estimates/preview', { body, signal })),
          unwrap(engine.POST('/api/v1/fit/estimates/rivals', { body, signal })),
        ]);
        if (!signal.aborted) setState({ result: estimate.result, rivals, problem: null });
      } catch (error) {
        if (!signal.aborted) setState((old) => ({ ...old, problem: toProblem(error) }));
      }
    }, WAIT_MS);
    return () => {
      clearTimeout(timer);
      ended.abort();
    };
  }, [lineId, wanted]);
  return state;
}
