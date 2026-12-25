/** Let models make rows for a draft, and follow the runs. */
import { Card, Notice } from '@nexgile/ui';
import { useState } from 'react';
import type { VersionDetails } from './api';
import { PairsForm } from './PairsForm';
import { RunsPanel } from './RunsPanel';

export function MakeTab(props: { details: VersionDetails; onChanged: () => void }) {
  const { version } = props.details;
  const [started, setStarted] = useState(0);
  return (
    <div className="nx-stack">
      <Card title="Questions and answers from passages">
        {version.state === 'draft' ? (
          <PairsForm version={version} onStarted={() => setStarted((old) => old + 1)} />
        ) : (
          <Notice tone="info">
            This version is frozen. Start a new draft from it to make more rows.
          </Notice>
        )}
      </Card>
      <Card title="Runs">
        <RunsPanel
          key={started}
          versionId={version.id}
          kinds={['pairs']}
          onEnded={props.onChanged}
        />
      </Card>
    </div>
  );
}
