/** The setting that says which model lines count. The app decides by it, and never by a guess. */
import { unwrap } from '@nexgile/api-client';
import { CheckboxField, Form, NumberField, parseNumber, RadioField, useForm } from '@nexgile/ui';
import { engine } from '../../../app/engine';
import type { Rule } from './words';

const MOST_DAYS = 28;

export function RuleForm(props: { rule: Rule; onSaved: () => void; onCancel: () => void }) {
  const { rule } = props;
  const form = useForm({
    initial: {
      when: rule.line_counts_when,
      days: String(rule.at_least_days),
      retrains: rule.count_retrains,
      experiments: rule.count_experiments,
    },
    validate: ({ when, days }) => {
      const count = parseNumber(days);
      const fits = count !== null && Number.isInteger(count) && count >= 1 && count <= MOST_DAYS;
      return {
        days:
          when === 'live_on_last_day' || fits
            ? null
            : `Enter a whole number from 1 to ${MOST_DAYS}.`,
      };
    },
    onSubmit: async ({ when, days, retrains, experiments }) => {
      await unwrap(
        engine.POST('/api/v1/cost/counting-rule', {
          body: {
            line_counts_when: when,
            at_least_days: when === 'live_for_days' ? Number(days) : rule.at_least_days,
            count_retrains: retrains,
            count_experiments: experiments,
          },
        }),
      );
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save the rule" onCancel={props.onCancel}>
      <RadioField<Rule['line_counts_when']>
        label="A model line counts when it was live"
        options={[
          { value: 'live_for_days', label: 'On a number of days of the month' },
          { value: 'live_on_last_day', label: 'On the last day of the month' },
        ]}
        {...form.field('when')}
      />
      {form.values.when === 'live_for_days' && (
        <NumberField
          label="At least"
          unit="days"
          hint="A day counts as soon as a version was live for a part of it."
          {...form.field('days')}
        />
      )}
      <CheckboxField
        label="Count each retrain too"
        hint="A training run whose model went live after another version."
        checked={form.values.retrains}
        onChange={(checked) => form.set('retrains', checked)}
      />
      <CheckboxField
        label="Count each experiment too"
        hint="A training run whose model did not go live."
        checked={form.values.experiments}
        onChange={(checked) => form.set('experiments', checked)}
      />
      <p className="nx-hint">
        Closed months keep the rule that they were closed with. The change is kept in the activity
        log.
      </p>
    </Form>
  );
}
