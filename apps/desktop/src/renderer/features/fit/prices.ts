/** What the price book offers now, for the lists to choose from. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { useRequest } from '@nexgile/ui';
import { engine } from '../../app/engine';

export type Price = Schemas['PriceView'];

/** One line for each way of buying, with its newest price. */
export function newest(entries: ReadonlyArray<Schemas['PriceEntryView']>, kind: Price['kind']) {
  return entries
    .filter((entry) => entry.withdrawn_at === null && entry.price.kind === kind)
    .map((entry) => entry.price)
    .toSorted((a, b) => a.item.localeCompare(b.item) || b.starts_on.localeCompare(a.starts_on))
    .filter((it, at, all) => all.findIndex((o) => o.item === it.item && o.path === it.path) === at);
}

export const labelOf = (price: Price): string =>
  `${price.item}, ${price.provider}: ${price.summary}`;

export const usePriceBook = () =>
  useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/pricing/prices', { params: { query: { limit: 200 } }, signal })),
    [],
  );
