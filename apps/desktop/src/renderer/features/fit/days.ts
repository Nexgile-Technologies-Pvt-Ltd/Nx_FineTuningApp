/** Days without a time. The engine counts them in UTC. */

const DAY_MS = 86_400_000;

/** The day a number of days from now, such as "2026-12-25". */
export const dayIn = (days: number): string =>
  new Date(Date.now() + days * DAY_MS).toISOString().slice(0, 10);

/** A day such as "2026-12-25" for reading. It has no time zone, so it never shifts. */
export function formatDay(day: string | null): string {
  if (day === null) return 'no data';
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeZone: 'UTC' }).format(
    new Date(`${day}T00:00:00Z`),
  );
}
