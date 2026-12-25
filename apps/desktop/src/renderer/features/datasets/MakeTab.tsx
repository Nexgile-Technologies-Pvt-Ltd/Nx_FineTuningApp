/** Make rows for a draft, mostly with models, and follow the runs. */
import { Card, Notice, RadioField } from '@nexgile/ui';
import { useState } from 'react';
import type { VersionDetails } from './api';
import { FillForm } from './FillForm';
import { PairsForm } from './PairsForm';
import { RefusalsForm } from './RefusalsForm';
import { RunsPanel } from './RunsPanel';
import { WorseForm } from './WorseForm';

// The runs that make rows. The others belong to the checks.
const MADE = ['pairs', 'made_up', 'unanswered', 'refusals', 'worse_answers'] as const;
export type MadeKind = (typeof MADE)[number];

export function MakeTab(props: {
  details: VersionDetails;
  /** What is chosen at the start. */
  first?: MadeKind;
  onChanged: () => void;
  onShowMix: () => void;
}) {
  const { version } = props.details;
  const [started, setStarted] = useState(0);
  const [what, setWhat] = useState<MadeKind>(props.first ?? 'pairs');
  const forms = {
    version,
    onStarted: () => setStarted((old) => old + 1),
    onAdded: props.onChanged,
    onShowMix: props.onShowMix,
  };
  return (
    <div className="nx-stack">
      <Card title="New rows">
        {version.state === 'draft' ? (
          <div className="nx-stack">
            <RadioField
              label="What do you want to make?"
              options={[
                {
                  value: 'pairs',
                  label: 'Questions and answers',
                  hint: 'A teacher writes them from passages of your documents.',
                },
                {
                  value: 'made_up',
                  label: 'Made-up questions for thin categories',
                  hint: 'Where documents are few. These rows are always marked as made up.',
                },
                {
                  value: 'unanswered',
                  label: 'Questions that your documents do not answer',
                  hint: 'They teach the model to say so, and not to guess.',
                },
                {
                  value: 'refusals',
                  label: 'Messages that the model should refuse',
                  hint: 'From your own list on “Categories”.',
                },
                {
                  value: 'worse_answers',
                  label: 'Pairs of a better and a worse answer',
                  hint: 'For preference tuning. Good answers must be there already.',
                },
              ]}
              value={what}
              onChange={setWhat}
            />
            {what === 'pairs' && <PairsForm {...forms} />}
            {(what === 'made_up' || what === 'unanswered') && <FillForm {...forms} what={what} />}
            {what === 'refusals' && <RefusalsForm {...forms} />}
            {what === 'worse_answers' && <WorseForm {...forms} />}
          </div>
        ) : (
          <Notice tone="info">
            This version is frozen. Start a new draft from it to make more rows.
          </Notice>
        )}
      </Card>
      <Card title="Runs">
        <RunsPanel key={started} versionId={version.id} kinds={MADE} onEnded={props.onChanged} />
      </Card>
    </div>
  );
}
