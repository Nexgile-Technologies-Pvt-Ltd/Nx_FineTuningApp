/** The training software for the runs of the cluster. The server loads it once. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  formatBytes,
  KeyValueList,
  Notice,
  Progress,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { engine } from '../../app/engine';
import type { ClusterOverview } from './words';

type Software = NonNullable<ClusterOverview['software']>;

const LOOK_WHILE_LOADING_MS = 2_000;

interface ClusterSoftwareProps {
  software: Software;
  /** The person may allow connections and load it. */
  mayLoad: boolean;
  onChanged: () => void;
}

export function ClusterSoftware({ software, mayLoad, onChanged }: ClusterSoftwareProps) {
  const [asking, setAsking] = useState(false);
  const { version, size_bytes: size, missing_bytes: missing, hosts, step } = software;
  const isLoading = step !== null;
  useEffect(() => {
    if (!isLoading) return;
    const timer = setInterval(onChanged, LOOK_WHILE_LOADING_MS);
    return () => clearInterval(timer);
  }, [isLoading, onChanged]);
  return (
    <Card title="Training software">
      {missing === 0 ? (
        <p>Version {version} is on this server. Each run gets a copy of it.</p>
      ) : isLoading ? (
        <Progress
          label={step}
          value={size ? (size - missing) / size : null}
          detail={`${formatBytes(size - missing)} of ${formatBytes(size)}`}
        />
      ) : hosts.length === 0 ? (
        <p>The first run takes version {version} from the file that belongs to this server.</p>
      ) : (
        <p>
          Version {version} is not on this server yet, and runs need it.{' '}
          {!mayLoad && 'Ask an admin to load it.'}
        </p>
      )}
      {software.problem && (
        <Notice tone="bad" title={software.problem}>
          {software.next_step}
        </Notice>
      )}
      {mayLoad && missing > 0 && !isLoading && hosts.length > 0 && (
        <div>
          <Button variant="primary" icon="download" onClick={() => setAsking(true)}>
            Load version {version}
          </Button>
        </div>
      )}
      <ConfirmDialog
        open={asking}
        title="Load the training software for the cluster?"
        confirmLabel="Allow and load"
        onConfirm={async () => {
          await unwrap(engine.POST('/api/v1/compute/cluster/software'));
          onChanged();
        }}
        onClose={() => setAsking(false)}
      >
        <KeyValueList
          items={[
            { label: 'Version', value: version },
            { label: 'To load', value: formatBytes(missing) },
            { label: 'From', value: hosts.join(', ') },
          ]}
        />
        <p>
          This server loads the software from its publishers, checks every file against a signed
          list, and sends a copy to each run. The cluster needs no internet.
        </p>
        <p>
          Parts of it belong to NVIDIA and come under its own licence. By loading the software you
          accept it. Read it here: https://docs.nvidia.com/cuda/eula/
        </p>
      </ConfirmDialog>
    </Card>
  );
}
