/** Make rows for a draft, mostly with models, and follow the runs. */
import { Card, Notice, RadioField } from '@nexgile/ui';
import { useState } from 'react';
import type { VersionDetails } from './api';
import { PairsForm } from './PairsForm';
import { RunsPanel } from './RunsPanel';
import { WorseForm } from './WorseForm';

// The runs that make rows. The others belong to the checks.
const MADE = ['pairs', 'worse_answers'] as const;

export function MakeTab(props: { details: VersionDetails; onChanged: () => void }) {
  const { version } = props.details;
  const [started, setStarted] = useState(0);
  const [what, setWhat] = useState<(typeof MADE)[number]>('pairs');
  const onStarted = () => setStarted((old) => old + 1);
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
                  value: 'worse_answers',
                  label: 'Pairs of a better and a worse answer',
                  hint: 'For preference tuning. Good answers must be there already.',
                },
              ]}
              value={what}
              onChange={setWhat}
            />
            {what === 'pairs' ? (
              <PairsForm version={version} onStarted={onStarted} />
            ) : (
              <WorseForm version={version} onStarted={onStarted} onAdded={props.onChanged} />
            )}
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
