/** Days without a time. The engine counts them in UTC. */

const DAY_MS = 86_400_000;

/** The day a number of days from now, such as "2026-12-25". */
export const dayIn = (days: number): string =>
  new Date(Date.now() + days * DAY_MS).toISOString().slice(0, 10);

/** How long ago something happened: "today", "yesterday", "5 days ago", "3 months ago". */
export function ago(iso: string, now: Date = new Date()): string {
  const midnight = (at: Date) => new Date(at.getFullYear(), at.getMonth(), at.getDate()).getTime();
  const days = Math.max(0, Math.round((midnight(now) - midnight(new Date(iso))) / DAY_MS));
  const words = (count: number, unit: Intl.RelativeTimeFormatUnit) =>
    new Intl.RelativeTimeFormat(undefined, { numeric: unit === 'day' ? 'auto' : 'always' }).format(
      -Math.round(count),
      unit,
    );
  if (days < 14) return words(days, 'day');
  if (days < 60) return words(days / 7, 'week');
  if (days < 730) return words(days / 30.44, 'month');
  return words(days / 365.25, 'year');
}
