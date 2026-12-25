/** What a few calls to a model say about a whole run. */
import type { Schemas } from '@nexgile/api-client';
import { formatDuration, formatMoney, formatNumber, KeyValueList, Notice } from '@nexgile/ui';

export function Estimate(props: {
  estimate: Schemas['DatasetEstimate'];
  /** What the model gets one by one. */
  steps: { title: string; one: string; many: string };
  warnings: readonly string[];
}) {
  const { estimate, steps, warnings } = props;
  return (
    <>
      <KeyValueList
        items={[
          { label: steps.title, value: formatNumber(estimate.steps) },
          { label: 'Rows, about', value: formatNumber(estimate.rows) },
          { label: 'Tokens to the model, about', value: formatNumber(estimate.input_tokens) },
          { label: 'Tokens from the model, about', value: formatNumber(estimate.output_tokens) },
          {
            label: 'Cost, about',
            value: formatMoney(estimate.cost_micros, estimate.currency ?? 'USD'),
          },
          { label: 'Time, at most about', value: formatDuration(estimate.seconds) },
        ]}
      />
      <p>
        {estimate.rows === null
          ? `No ${steps.one} worked, so there is nothing to count from.`
          : `Counted up from the ${steps.many} below. Longer ${steps.many} cost more, so the end can differ.`}
      </p>
      {warnings.map((warning) => (
        <Notice key={warning} tone="warn">
          {warning}
        </Notice>
      ))}
    </>
  );
}
