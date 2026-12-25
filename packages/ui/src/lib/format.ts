/**
 * Numbers, money and times in the user's own language and time zone. Use these
 * and not your own, so that the same value looks the same on every screen, in
 * every table and in every export.
 */

type Locale = string | undefined;

export const NO_VALUE = 'no data';

export function formatNumber(
  value: number | null | undefined,
  options: Intl.NumberFormatOptions = {},
  locale?: Locale,
): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_VALUE;
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 2, ...options }).format(value);
}

/** 1284 stays 1,284. 12900 becomes 12.9K. */
export function formatCompact(value: number | null | undefined, locale?: Locale): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_VALUE;
  if (Math.abs(value) < 10_000) return formatNumber(value, {}, locale);
  return new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 1 }).format(
    value,
  );
}

/** 0.934 becomes 93.4%. */
export function formatShare(value: number | null | undefined, locale?: Locale): string {
  return formatNumber(value, { style: 'percent', maximumFractionDigits: 1 }, locale);
}

/** Money is kept in whole millionths of a currency unit. */
export function formatMoney(
  micros: number | null | undefined,
  currency: string,
  locale?: Locale,
): string {
  if (micros === null || micros === undefined || Number.isNaN(micros)) return NO_VALUE;
  const value = micros / 1_000_000;
  // A price such as 0.0004 must not be shown as 0.00.
  const small = value !== 0 && Math.abs(value) < 0.01;
  return new Intl.NumberFormat(locale, {
    style: 'currency',
    currency,
    ...(small ? { maximumSignificantDigits: 2 } : {}),
  }).format(value);
}

const UNITS = ['bytes', 'KB', 'MB', 'GB', 'TB'] as const;

/** Powers of 1,000, as disks and downloads are sold. */
export function formatBytes(bytes: number | null | undefined, locale?: Locale): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return NO_VALUE;
  let value = bytes;
  let unit = 0;
  while (Math.abs(value) >= 1000 && unit < UNITS.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${formatNumber(value, { maximumFractionDigits: 1 }, locale)} ${UNITS[unit]}`;
}

/** Powers of 1,024, as GPUs and their tools count: a card of "24 GB" has 24 times 1,024³ bytes. */
export function formatMemory(bytes: number | null | undefined, locale?: Locale): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return NO_VALUE;
  const large = Math.abs(bytes) >= 1024 ** 3;
  const value = bytes / 1024 ** (large ? 3 : 2);
  const digits = { maximumFractionDigits: large ? 1 : 0 };
  return `${formatNumber(value, digits, locale)} ${large ? 'GB' : 'MB'}`;
}

export function formatDateTime(
  iso: string | number | Date | null | undefined,
  options: { locale?: Locale; timeZone?: string; seconds?: boolean } = {},
): string {
  if (iso === null || iso === undefined) return NO_VALUE;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return NO_VALUE;
  return new Intl.DateTimeFormat(options.locale, {
    dateStyle: 'medium',
    timeStyle: options.seconds ? 'medium' : 'short',
    timeZone: options.timeZone,
  }).format(date);
}

/** A day without a time, such as "2026-12-25". It is the same day in every time zone. */
export function formatDate(day: string | null | undefined, locale?: Locale): string {
  const parts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day ?? '');
  if (!parts) return NO_VALUE;
  const date = new Date(Date.UTC(Number(parts[1]), Number(parts[2]) - 1, Number(parts[3])));
  return new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeZone: 'UTC' }).format(date);
}

/** 95 seconds become "1 min 35 s". */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return NO_VALUE;
  const total = Math.max(0, Math.round(seconds));
  const h = Math.floor(total / 3600);
  const min = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return min > 0 ? `${h} h ${min} min` : `${h} h`;
  if (min > 0) return s > 0 ? `${min} min ${s} s` : `${min} min`;
  return `${s} s`;
}

export function plural(count: number, one: string, many: string, locale?: Locale): string {
  return `${formatNumber(count, {}, locale)} ${count === 1 ? one : many}`;
}
