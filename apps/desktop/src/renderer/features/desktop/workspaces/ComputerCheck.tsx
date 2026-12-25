/** What this computer can do, in a few lines, before the first project (DSK-5). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { Card, formatNumber, KeyValueList, Load, useRequest } from '@nexgile/ui';
import { engine } from '../../../app/engine';

type Report = Schemas['ProbeReport'];

const GIB = 1024 ** 3;
const memory = (bytes: number | null | undefined) =>
  bytes == null ? null : `${formatNumber(bytes / GIB, { maximumFractionDigits: 1 })} GB`;

export function ComputerCheck() {
  const report = useRequest(async (signal) => {
    const status = await unwrap(engine.GET('/api/v1/core/status', { signal }));
    // The module that checks the computer may be switched off.
    if (!status.modules.some((one) => one.name === 'compute' && one.source === 'real')) return null;
    return unwrap(engine.GET('/api/v1/compute/probe', { signal }));
  }, []);
  return (
    <Load state={report} loadingLabel="Checking this computer">
      {(found) =>
        found && (
          <Card title="This computer">
            <KeyValueList items={facts(found)} />
            <p className="nx-hint">
              A larger model can still be trained on a GPU server. The screen “Compute” has the
              details.
            </p>
          </Card>
        )
      }
    </Load>
  );
}

export function facts({ machine, verdicts }: Report): { label: string; value: string }[] {
  const largest = (chat: boolean) =>
    verdicts
      .filter((one) => (one.method === 'chat') === chat)
      .filter((one) => one.ability === 'runs' || one.ability === 'runs_slowly')
      .sort((a, b) => b.parameters - a.parameters)[0]?.model_size;
  const gpus = machine.gpus.map((gpu) => {
    const size = memory(gpu.memory_total_bytes);
    return size ? `${gpu.name} (${size})` : gpu.name;
  });
  const chat = largest(true);
  const training = largest(false);
  return [
    { label: 'Memory', value: memory(machine.memory_total_bytes) ?? 'not available' },
    { label: 'GPU', value: gpus.join(', ') || 'None found' },
    { label: 'Chat with a model', value: chat ? `Up to ${chat}` : 'Not on this computer' },
    { label: 'Train a model', value: training ? `Up to ${training}` : 'Not on this computer' },
  ];
}
