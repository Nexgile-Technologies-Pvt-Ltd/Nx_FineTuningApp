/**
 * What the engine sends when something goes wrong: `application/problem+json`
 * with a stable code, a plain sentence and a next step (docs/architecture.md).
 */
export interface Problem {
  code: string;
  detail: string;
  next_step: string;
  /** Messages for single form fields, by field name. */
  errors?: Record<string, string>;
}

export function isProblem(value: unknown): value is Problem {
  if (typeof value !== 'object' || value === null) return false;
  const v = value as Record<string, unknown>;
  return (
    typeof v['code'] === 'string' &&
    typeof v['detail'] === 'string' &&
    typeof v['next_step'] === 'string'
  );
}

/** Turns anything that was thrown into something that can be shown to a person. */
export function toProblem(error: unknown): Problem {
  if (isProblem(error)) return error;
  if (typeof error === 'object' && error !== null) {
    const inner = (error as { problem?: unknown }).problem;
    if (isProblem(inner)) return inner;
  }
  const detail = error instanceof Error && error.message ? error.message : 'Something went wrong.';
  return {
    code: 'ui.unexpected',
    detail,
    next_step: 'Try again. If it happens again, create a diagnostics file from the Help menu.',
  };
}
