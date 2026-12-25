/** What the forms for the parts of a policy share. */
import { parseNumber } from '@nexgile/ui';
import type { Policy } from './policy';

export interface PolicyFormProps {
  policy: Policy;
  onSave: (policy: Policy) => Promise<void>;
  onCancel: () => void;
}

export interface FormProps<Part> extends PolicyFormProps {
  old: Part;
  choices: Choices;
}

export interface Choices {
  /** The IDs of model lines, without `line:`. */
  lines: Array<{ value: string; label: string }>;
  models: Array<{ value: string; label: string }>;
  agents: Array<{ value: string; label: string }>;
}

export const asOption = (value: string) => ({ value, label: value });

export function nameProblem(name: string, taken: readonly string[], old: string | undefined) {
  const word = name.trim();
  if (!word) return 'Enter a name.';
  return word !== old && taken.includes(word) ? 'This name is taken.' : null;
}

export function wholeNumberProblem(text: string, from: number, to: number): string | null {
  const value = parseNumber(text);
  const right = value !== null && Number.isInteger(value) && value >= from && value <= to;
  return right ? null : `Enter a whole number from ${from} to ${to}.`;
}
