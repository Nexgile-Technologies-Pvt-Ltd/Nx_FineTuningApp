/** What a person decides about the steps back: the end of one, and the rules (MON-6). */
import { unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  Dialog,
  Form,
  formatNumber,
  NumberField,
  parseNumber,
  TextAreaField,
  useForm,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { StepBack, StepBackWatch } from './StepBack';

export function CloseStepBackDialog(props: {
  stepBack: StepBack;
  onClose: () => void;
  onDone: () => void;
}) {
  const { stepBack, onClose, onDone } = props;
  const held = stepBack.steps.findLast((it) => it.to === 'next_model' && it.state === 'done');
  const form = useForm({
    initial: { reason: '', let_answer: false },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/step-backs/{step_back_id}/close', {
          params: { path: { step_back_id: stepBack.id } },
          body: { reason: values.reason.trim(), let_answer: values.let_answer },
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Close this step back" onClose={onClose}>
      <Form form={form} submitLabel="Close it" onCancel={onClose}>
        <p>
          {held
            ? `${held.version_name} stays held back, and ${held.to_name} goes on answering, unless you choose otherwise here.`
            : 'What answers now goes on answering. To bring the other version back, release it again.'}{' '}
          From now on the app watches the live version anew.
        </p>
        {held && (
          <CheckboxField
            label={`Let ${held.version_name} answer real users again`}
            {...form.check('let_answer')}
          />
        )}
        <TextAreaField
          label="Reason"
          hint="What you found or did. It is kept with the step back and in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}

const plain = (value: number) => formatNumber(value, { useGrouping: false }, 'en');

/** Null for a good number, or what to enter instead. */
function between(text: string, low: number, high: number, whole = false): string | null {
  const value = parseNumber(text);
  if (value !== null && value >= low && value <= high && !(whole && !Number.isInteger(value))) {
    return null;
  }
  return `Enter a ${whole ? 'whole ' : ''}number from ${formatNumber(low)} to ${formatNumber(high)}.`;
}

export function StepBackRulesDialog(props: {
  watch: StepBackWatch;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { watch, onClose, onSaved } = props;
  const { rules } = watch;
  const form = useForm({
    initial: {
      is_on: rules.is_on ?? true,
      off_reason: rules.off_reason ?? '',
      minutes: plain(rules.minutes ?? 10),
      fewest: plain(rules.fewest_requests ?? 20),
      errors: plain((rules.most_errors ?? 0.25) * 100),
      slowest: rules.slowest_seconds == null ? '' : plain(rules.slowest_seconds),
      drop: rules.quality_drop == null ? '' : plain(rules.quality_drop * 100),
    },
    validate: (values) => ({
      off_reason:
        values.is_on || values.off_reason.trim()
          ? null
          : 'Write why the app may not step back by itself.',
      minutes: between(values.minutes, 2, 1440, true),
      fewest: between(values.fewest, 5, 100_000, true),
      errors: between(values.errors, 5, 95),
      slowest: values.slowest.trim() ? between(values.slowest, 0.1, 3600) : null,
      drop: values.drop.trim() ? between(values.drop, 5, 100) : null,
    }),
    onSubmit: async (values) => {
      const share = (text: string) => (parseNumber(text) ?? 0) / 100;
      await unwrap(
        engine.PUT('/api/v1/monitoring/lines/{line_id}/step-back/rules', {
          params: { path: { line_id: watch.line_id } },
          body: {
            is_on: values.is_on,
            off_reason: values.is_on ? null : values.off_reason.trim(),
            minutes: parseNumber(values.minutes) ?? 0,
            fewest_requests: parseNumber(values.fewest) ?? 0,
            most_errors: share(values.errors),
            slowest_seconds: values.slowest.trim() ? parseNumber(values.slowest) : null,
            quality_drop: values.drop.trim() ? share(values.drop) : null,
          },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title={`When ${watch.line_name} fails`} onClose={onClose}>
      <Form form={form} submitLabel="Save the rules" onCancel={onClose}>
        <p>
          A step back by mistake costs something too. So each limit has to be passed clearly, and
          with enough requests.
        </p>
        <CheckboxField
          label="Step back by itself"
          hint="Without this, the app only gives an alert."
          {...form.check('is_on')}
        />
        {!form.values.is_on && (
          <TextAreaField
            label="Why not?"
            hint="The page shows it until the app may step back again."
            maxLength={2000}
            {...form.field('off_reason')}
          />
        )}
        <NumberField
          label="Look at the last"
          unit="minutes"
          hint="A version that always fails is left within this time."
          {...form.field('minutes')}
        />
        <NumberField label="At least" unit="requests" {...form.field('fewest')} />
        <NumberField label="Requests without an answer" unit="%" {...form.field('errors')} />
        <NumberField
          label="95 of 100 answers within"
          unit="seconds"
          optional
          hint="Empty: the time is not looked at."
          {...form.field('slowest')}
        />
        <NumberField
          label="Fewer good answers than at the start"
          unit="points"
          optional
          hint="Empty: the quality is not looked at here. Alerts about it still come."
          {...form.field('drop')}
        />
      </Form>
    </Dialog>
  );
}
