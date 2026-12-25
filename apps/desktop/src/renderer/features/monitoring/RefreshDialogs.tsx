/** What a person decides about refreshes: start one, stop one, and the rules (MON-4, MON-5). */
import { unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  Dialog,
  Form,
  formatNumber,
  NumberField,
  Notice,
  parseNumber,
  TextAreaField,
  useForm,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { Refresh, RefreshWatch } from './refresh';

interface Props {
  watch: RefreshWatch;
  onClose: () => void;
  onSaved: () => void;
}

export function StartRefreshDialog(props: Props & { versionName: string }) {
  const { watch, versionName, onClose, onSaved } = props;
  const form = useForm({
    initial: { reason: '', from_the_start: false },
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/lines/{line_id}/refreshes', {
          params: { path: { line_id: watch.line_id } },
          body: { reason: values.reason.trim(), from_the_start: values.from_the_start },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title={`Refresh ${versionName}`} onClose={onClose}>
      <Form form={form} submitLabel="Start the refresh" onCancel={onClose}>
        <p>
          The app trains a new candidate and tests it.{' '}
          {watch.rules.goes_live_alone
            ? 'If it passes everything, it goes live and nobody is asked.'
            : `${versionName} stays live until the release of the new one is decided.`}
        </p>
        <CheckboxField
          label="Start again from the base model"
          hint="A model that goes on does not forget what it has learnt. This takes longer, because all rows that still hold are trained again."
          {...form.check('from_the_start')}
        />
        <TextAreaField
          label="Why now?"
          hint="It is kept with the refresh."
          optional
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}

export function StopRefreshDialog(props: {
  refresh: Refresh;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { refresh, onClose, onSaved } = props;
  const form = useForm({
    initial: { reason: '' },
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/refreshes/{refresh_id}/cancel', {
          params: { path: { refresh_id: refresh.id } },
          body: { reason: values.reason.trim() },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title="Stop this refresh" onClose={onClose}>
      <Form form={form} submitLabel="Stop it" onCancel={onClose}>
        <p>
          Its training or test stops too. The rows that it has written stay, and{' '}
          {refresh.from_version_name} stays live.
        </p>
        <TextAreaField label="Reason" optional maxLength={2000} {...form.field('reason')} />
      </Form>
    </Dialog>
  );
}

const plain = (value: number) => formatNumber(value, { useGrouping: false }, 'en');

/** Null for a good number, or what to enter instead. */
function between(text: string, low: number, high: number): string | null {
  const value = parseNumber(text);
  if (value !== null && Number.isInteger(value) && value >= low && value <= high) return null;
  return `Enter a whole number from ${formatNumber(low)} to ${formatNumber(high)}.`;
}

export function RefreshRulesDialog({ watch, onClose, onSaved }: Props) {
  const { rules } = watch;
  const form = useForm({
    initial: {
      is_automatic: rules.is_automatic ?? false,
      wait: plain(rules.wait_hours ?? 24),
      days: plain(rules.days_between ?? 7),
      keep: plain(rules.keep_percent ?? 20),
    },
    validate: (values) => ({
      wait: between(values.wait, 0, 720),
      days: between(values.days, 0, 365),
      keep: between(values.keep, 1, 100),
    }),
    onSubmit: async (values) => {
      await unwrap(
        engine.PUT('/api/v1/monitoring/lines/{line_id}/refresh/rules', {
          params: { path: { line_id: watch.line_id } },
          body: {
            is_automatic: values.is_automatic,
            wait_hours: parseNumber(values.wait) ?? 0,
            days_between: parseNumber(values.days) ?? 0,
            keep_percent: parseNumber(values.keep) ?? 0,
          },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title="Rules for a refresh" onClose={onClose}>
      <Form form={form} submitLabel="Save the rules" onCancel={onClose}>
        <CheckboxField
          label="Start by itself"
          hint="When documents change, or when the live version fails a test. A person still allows each one, unless that decision is turned off for the project."
          {...form.check('is_automatic')}
        />
        {form.values.is_automatic && (
          <>
            <NumberField
              label="Wait after the first change"
              unit="hours"
              hint="So that many changes come into one refresh."
              {...form.field('wait')}
            />
            <NumberField
              label="From one to the next at least"
              unit="days"
              {...form.field('days')}
            />
          </>
        )}
        <NumberField
          label="Earlier rows that are trained again"
          unit="%"
          hint="Without them, a model forgets some of what it could do before. 20% is a proposal and not measured with your data."
          {...form.field('keep')}
        />
      </Form>
    </Dialog>
  );
}

export function GoesLiveAloneDialog({ watch, onClose, onSaved }: Props) {
  const isOn = watch.rules.goes_live_alone ?? false;
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.PUT('/api/v1/monitoring/lines/{line_id}/refresh/goes-live-alone', {
          params: { path: { line_id: watch.line_id } },
          body: { is_on: !isOn, reason: values.reason.trim() },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog
      open
      title={
        isOn ? 'Ask before a candidate goes live' : 'Let candidates go live without a question'
      }
      onClose={onClose}
    >
      <Form form={form} submitLabel={isOn ? 'Ask again' : 'Allow it'} onCancel={onClose}>
        {isOn ? (
          <p>From now on a person decides about each release of this model line again.</p>
        ) : (
          <Notice tone="warn" title="Nobody looks at the model before real users get its answers">
            <p>
              A candidate of a refresh goes live as soon as it has passed all tests. Each evidence
              pack says that you allowed it, and why. Where two people have to approve, the app
              still asks.
            </p>
          </Notice>
        )}
        <TextAreaField
          label="Reason"
          hint="It is kept in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}
