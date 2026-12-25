/** How far the download of a base model is. Its run starts by itself after that. */
import { formatBytes, formatDuration, Progress } from '@nexgile/ui';
import { big, type Run } from './data';

export function ModelDownload({ loading }: { loading: NonNullable<Run['loading']> }) {
  const done = big(loading.done_bytes) ?? 0;
  const total = big(loading.total_bytes);
  const left =
    loading.seconds_left === null
      ? 'the time left is not known yet'
      : `${formatDuration(loading.seconds_left)} left`;
  return (
    <Progress
      label="Downloading the base model"
      value={total ? done / total : null}
      detail={total ? `${formatBytes(done)} of ${formatBytes(total)}, ${left}` : left}
    />
  );
}
