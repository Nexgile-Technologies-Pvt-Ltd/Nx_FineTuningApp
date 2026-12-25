/** The day of a moment in the time zone of the computer, as a date field wants it. */
export function localDate(moment: string, addDays = 0): string {
  const day = new Date(moment);
  day.setDate(day.getDate() + addDays);
  const two = (value: number) => String(value).padStart(2, '0');
  return `${day.getFullYear()}-${two(day.getMonth() + 1)}-${two(day.getDate())}`;
}

/** The last second of a day that somebody chose. */
export const endOfDay = (day: string) => new Date(`${day}T23:59:59`).toISOString();
