/** Words and numbers of the price book. */
import type { Schemas } from '@nexgile/api-client';
import { formatMoney, formatNumber } from '@nexgile/ui';

export type Price = Schemas['PriceView'];
export type PriceEntry = Schemas['PriceEntryView'];
export type PathKind = Schemas['PathKind'];

const PATH_KINDS: Record<PathKind, string> = {
  direct: 'Direct contract',
  marketplace: 'Cloud marketplace',
  cloud_region: 'Cloud region',
  own_gpu: 'Own or rented GPUs',
};

export const pathKindLabel = (kind: PathKind): string => PATH_KINDS[kind];

export function pathLabel(price: Pick<Price, 'path_kind' | 'provider' | 'region'>): string {
  return [pathKindLabel(price.path_kind), price.provider, price.region].filter(Boolean).join(', ');
}

export function money(amount: Schemas['Money'] | null | undefined): string {
  return amount
    ? formatMoney(Number(amount.amount_micros), amount.currency)
    : formatMoney(null, '');
}

/** A rate with all its digits: $0.125 for 1M tokens must not turn into $0.13. */
export function exact(amount: Schemas['Money'] | null | undefined): string {
  if (!amount) return money(null);
  return formatNumber(Number(amount.amount_micros) / 1_000_000, {
    style: 'currency',
    currency: amount.currency,
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  });
}

/** A price in one line, for a table. */
export function priceLabel(price: Price): string {
  if (price.kind === 'gpu') return `${exact(price.hourly)} an hour`;
  const [rate] = price.rates;
  if (!rate) return money(null);
  const more = price.rates.length > 1 ? ', more for long prompts' : '';
  return `${exact(rate.input)} in, ${exact(rate.output)} out${more}`;
}

/** A day such as "2026-12-25". It has no time and no time zone, so it never shifts. */
export function formatDay(day: string): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeZone: 'UTC' }).format(
    new Date(`${day}T00:00:00Z`),
  );
}

/** Prices count from 00:00 UTC, so today is the day in UTC. */
export const today = (): string => new Date().toISOString().slice(0, 10);
