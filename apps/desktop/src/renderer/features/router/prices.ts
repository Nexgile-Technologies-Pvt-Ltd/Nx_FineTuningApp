/** The ways to an answer and their prices: types and words. */
import type { Schemas } from '@nexgile/api-client';
import { formatDate, formatMoney, formatNumber, NO_VALUE, plural, type Tone } from '@nexgile/ui';

export type Comparison = Schemas['PriceComparisonView'];
export type Path = Schemas['PathView'];
export type OwnGpus = Schemas['OwnGpusView'];
export type OwnGpuPrice = Schemas['OwnGpuPriceView'];
type Money = Schemas['Money'];

const PATH_KINDS: Record<NonNullable<Path['path_kind']>, string> = {
  direct: 'Direct contract',
  marketplace: 'Cloud marketplace',
  cloud_region: 'Cloud region',
  own_gpu: 'Own GPUs',
};

/** Below this share of the paid hours, idle time makes most of the price (proposed). */
const NEARLY_IDLE_PERCENT = 20;

export function money(amount: Money | null | undefined): string {
  return amount ? formatMoney(Number(amount.amount_micros), amount.currency) : NO_VALUE;
}

/** A rate with all its digits: $0.125 must not turn into $0.13. */
function exact(amount: Money): string {
  return formatNumber(Number(amount.amount_micros) / 1_000_000, {
    style: 'currency',
    currency: amount.currency,
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  });
}

export function wayWords(path: Path): string {
  if (path.path === null) return 'Not entered';
  if (path.path === 'own_gpu:local') return 'This computer';
  if (path.path_kind === null) return path.path;
  return `${PATH_KINDS[path.path_kind]}, ${path.provider}`;
}

export function regionWords(path: Path): string {
  if (path.region === null) return 'Region not known';
  return path.region === 'local' ? 'The data stays on this computer' : `Region ${path.region}`;
}

/** The price as the price book has it, with the day from which it counts. */
export function rateWords(path: Path): string {
  if (path.is_free) return 'Nothing extra for each request';
  if (path.own_gpu?.hourly) {
    const { plan, hourly } = path.own_gpu;
    const gpus = plan.gpu_count === 1 ? '' : ` for each of ${plan.gpu_count} GPUs`;
    return `${exact(hourly)} an hour${gpus}`;
  }
  if (!path.rates) return NO_VALUE;
  const { input, cached_input: cached, output, over_input_tokens: over } = path.rates;
  const parts = [`${exact(input)} in`];
  if (cached) parts.push(`${exact(cached)} cached`);
  parts.push(`${exact(output)} out`);
  if (over > 0) parts.push(`for requests over ${formatNumber(over)} tokens`);
  return parts.join(', ');
}

export function sinceWords(path: Path): string | null {
  return path.starts_on ? `Counts from ${formatDate(path.starts_on)}` : null;
}

/** Everything that a price for own GPUs assumes, in one or two sentences. */
export function assumptionWords(price: OwnGpuPrice): string {
  const { plan } = price;
  const gpus = plural(plan.gpu_count, 'GPU', 'GPUs');
  const hours = plural(price.paid_hours, 'paid hour', 'paid hours');
  const tokens = `${formatNumber(price.tokens)} tokens`;
  if (!price.is_measured) {
    return `${gpus}, ${hours} a day and ${tokens} a day, as you expect. Measured tokens count after the first full day.`;
  }
  const days = plural(price.days, 'full day', 'full days');
  return `${gpus}, ${hours} and ${tokens}, measured in the last ${days}.`;
}

export function howBusy(price: OwnGpuPrice): { tone: Tone; words: string; why: string } | null {
  if (price.use_percent === null) return null;
  const share = `${formatNumber(price.use_percent, { maximumFractionDigits: 1 })}%`;
  const words = `Worked ${share} of the paid hours`;
  const best = price.per_million_at_full_use;
  const full = best ? ` At full use, 1M tokens would cost ${money(best)}.` : '';
  if (price.use_percent >= NEARLY_IDLE_PERCENT) return { tone: 'good', words, why: full.trim() };
  return {
    tone: 'warn',
    words: `Nearly idle: ${words.toLowerCase()}`,
    why: `The price for tokens is high because idle hours cost the same.${full}`,
  };
}

export function sizeWords(size: Comparison['size']): string {
  if (size.source === 'measured') {
    return `The average of ${plural(size.requests, 'request', 'requests')} in the last 30 days.`;
  }
  if (size.source === 'given') return 'As you entered it.';
  return 'An example, because no request was counted yet. Enter the size that you expect.';
}
