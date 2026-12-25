/** Starts a run: which model answers the questions, and whether the blind part is used. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  Dialog,
  Form,
  Load,
  NumberField,
  parseNumber,
  RadioField,
  SelectField,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useRef, useState } from 'react';
import { engine } from '../../app/engine';
import type { VersionInfo } from './data';
import { FrontierDialog } from './FrontierDialog';

type Choices = Schemas['LineChoices'];

export interface NewRunDialogProps {
  open: boolean;
  info: VersionInfo;
  onClose: () => void;
  onStarted: (runId: string) => void;
}

export function NewRunDialog({ open, ...rest }: NewRunDialogProps) {
  return (
    <Dialog open={open} title="Start a run" size="large" onClose={rest.onClose}>
      <NewRun {...rest} />
    </Dialog>
  );
}

type FormProps = Omit<NewRunDialogProps, 'open'>;

function NewRun(props: FormProps) {
  const lineId = props.info.test_set.line_id;
  const [choosing, setChoosing] = useState(false);
  const choices = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/lines/{line_id}', {
          params: { path: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
  return (
    <Load state={choices} loadingLabel="Loading the models">
      {(data) => (
        <>
          <NewRunForm {...props} choices={data} onChooseFrontier={() => setChoosing(true)} />
          <FrontierDialog
            open={choosing}
            lineId={lineId}
            choices={data}
            onClose={() => setChoosing(false)}
            onSaved={() => {
              setChoosing(false);
              if (choices.status === 'ready') choices.reload();
            }}
          />
        </>
      )}
    </Load>
  );
}

interface Values {
  kind: 'version' | 'model';
  version: string;
  model: string;
  prompt: string;
  repeats: string;
  blind: boolean;
}

function NewRunForm(props: FormProps & { choices: Choices; onChooseFrontier: () => void }) {
  const { info, choices, onClose, onStarted } = props;
  const set = info.test_set;
  // A second press after a lost answer has to find the same run.
  const key = useRef(crypto.randomUUID());
  const frontier = choices.frontier.frontier_model_id;
  const frontierName = choices.models.find((model) => model.model_id === frontier)?.name;
  const looksLeft = set.blind_run_limit - set.blind_runs_used;
  const canBlind = set.blind_state === 'blind' && looksLeft > 0;

  const form = useForm<Values>({
    initial: {
      kind: choices.versions.length > 0 ? 'version' : 'model',
      version: choices.versions[0]?.version_id ?? '',
      model: '',
      prompt: '',
      repeats: '1',
      blind: false,
    },
    validate: (values) => {
      const repeats = parseNumber(values.repeats);
      return {
        version: values.kind === 'version' && !values.version ? 'Choose a version.' : null,
        model: values.kind === 'model' && !values.model ? 'Choose a model.' : null,
        repeats:
          repeats === null || !Number.isInteger(repeats) || repeats < 1 || repeats > 20
            ? 'Enter a whole number from 1 to 20.'
            : null,
      };
    },
    onSubmit: async (values) => {
      const run = await unwrap(
        engine.POST('/api/v1/evaluation/runs', {
          body: {
            test_set_id: set.id,
            test_set_version: set.version,
            subject: {
              ...(values.kind === 'version'
                ? { version_id: values.version }
                : { model_id: values.model }),
              prompt: values.prompt.trim() || null,
              repeats: parseNumber(values.repeats) ?? 1,
              temperature: 0,
              max_output_tokens: 1024,
              seed: 0,
            },
            include_blind: values.blind,
            idempotency_key: key.current,
          },
        }),
      );
      onStarted(run.id);
    },
  });
  const { values } = form;

  return (
    <Form form={form} submitLabel="Start the run" onCancel={onClose}>
      <RadioField
        label="What to test"
        inline
        options={[
          {
            value: 'version',
            label: 'A version of this model line',
            ...(choices.versions.length === 0
              ? { blockedReason: 'There is no version yet. Train one first.' }
              : {}),
          },
          { value: 'model', label: 'A model that is not tuned' },
        ]}
        {...form.field('kind')}
      />
      {values.kind === 'version' ? (
        <SelectField
          label="Version"
          placeholder="Choose a version"
          options={choices.versions.map((version) => ({
            value: version.version_id,
            label: `${version.name} (${version.status})`,
          }))}
          {...form.field('version')}
        />
      ) : (
        <SelectField
          label="Model"
          placeholder="Choose a model"
          hint="Test the untuned model too. Then you see what the tuning really adds."
          options={choices.models.map((model) => ({
            value: model.model_id,
            label: model.hosted ? `${model.name} (outside provider, costs money)` : model.name,
          }))}
          {...form.field('model')}
        />
      )}
      <TextAreaField
        label="Instructions for the model"
        optional
        hint="Without your own text it gets the instructions of the test set."
        rows={3}
        maxLength={20_000}
        {...form.field('prompt')}
      />
      <NumberField
        label="Times to ask each question"
        hint="Ask 3 or more times when answers change from one time to the next. A case passes when more than half of its answers pass."
        maxLength={2}
        {...form.field('repeats')}
      />
      {canBlind ? (
        <CheckboxField
          label="Use the blind part too"
          hint={`The gate needs one run with it. ${looksLeft} of ${set.blind_run_limit} such runs are left, and each one is recorded.`}
          {...form.check('blind')}
        />
      ) : (
        set.blind_state === 'blind' && (
          <p className="nx-hint">
            The blind part was used in {set.blind_runs_used} runs, and {set.blind_run_limit} are
            allowed. Replace the blind cases to use it again.
          </p>
        )
      )}
      {set.kind && set.kind !== 'quality' ? (
        <p>
          The same cases also go to the model before tuning, because only the difference shows what
          tuning did.
        </p>
      ) : (
        <p>
          {frontier ? (
            <>
              Compared with the frontier model{' '}
              <strong dir="auto">{frontierName ?? frontier}</strong> and with the live version.
            </>
          ) : (
            'Compared with the live version. No frontier model is chosen for this model line.'
          )}{' '}
          <Button size="small" onClick={props.onChooseFrontier}>
            {frontier ? 'Change the frontier model' : 'Choose a frontier model'}
          </Button>
        </p>
      )}
    </Form>
  );
}
