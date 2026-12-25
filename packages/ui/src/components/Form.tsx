import { useCallback, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react';

import { plural } from '../lib/format';
import { toProblem, type Problem } from '../lib/problem';
import { useUnsavedChanges } from '../lib/unsaved';
import { Button } from './Button';
import { ErrorState, Notice } from './states';

export type FormErrors<V> = Partial<Record<keyof V & string, string | null | undefined>>;

export interface FormOptions<V> {
  initial: V;
  /** Returns one message for each field that is wrong, or nothing. */
  validate?: (values: V) => FormErrors<V>;
  /**
   * Saves the values. Throw the engine's problem when it refuses: its `errors`
   * go to the fields, and the rest is shown above the buttons.
   */
  onSubmit: (values: V) => void | Promise<void>;
}

export interface FormState<V> {
  values: V;
  errors: FormErrors<V>;
  problem: Problem | null;
  busy: boolean;
  dirty: boolean;
  set: <K extends keyof V & string>(name: K, value: V[K]) => void;
  /** Everything a text, number, select or radio field needs. */
  field: <K extends keyof V & string>(
    name: K,
  ) => { name: K; value: V[K]; onChange: (value: V[K]) => void; error: string | null };
  /** Everything a checkbox needs. */
  check: <K extends keyof V & string>(
    name: K,
  ) => { name: K; checked: boolean; onChange: (value: boolean) => void; error: string | null };
  submit: () => Promise<boolean>;
}

function clean<V>(errors: FormErrors<V>): FormErrors<V> {
  return Object.fromEntries(Object.entries(errors).filter(([, text]) => text)) as FormErrors<V>;
}

export function useForm<V extends object>(options: FormOptions<V>): FormState<V> {
  const { initial, validate, onSubmit } = options;
  const [start, setStart] = useState(initial);
  const [values, setValues] = useState(initial);
  const [errors, setErrors] = useState<FormErrors<V>>({});
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const running = useRef(false);

  const dirty = useMemo(
    () =>
      (Object.keys(values) as Array<keyof V>).some((key) => !Object.is(values[key], start[key])),
    [values, start],
  );

  const set = useCallback(<K extends keyof V & string>(name: K, value: V[K]) => {
    setValues((old) => ({ ...old, [name]: value }));
    setErrors((old) => (old[name] ? { ...old, [name]: null } : old));
  }, []);

  async function submit(): Promise<boolean> {
    // Two quick presses of Enter must not save twice.
    if (running.current) return false;
    setProblem(null);
    const found = clean(validate?.(values) ?? {});
    setErrors(found);
    if (Object.keys(found).length > 0) return false;
    running.current = true;
    setBusy(true);
    try {
      await onSubmit(values);
      setStart(values);
      return true;
    } catch (error) {
      const refused = toProblem(error);
      const known: Record<string, string> = {};
      const other: string[] = [];
      for (const [name, text] of Object.entries(refused.errors ?? {})) {
        if (name in values) known[name] = text;
        else other.push(text);
      }
      setErrors(known as FormErrors<V>);
      if (Object.keys(known).length === 0 || other.length > 0) {
        setProblem({ ...refused, detail: [refused.detail, ...other].join(' ') });
      }
      return false;
    } finally {
      running.current = false;
      setBusy(false);
    }
  }

  return {
    values,
    errors,
    problem,
    busy,
    dirty,
    set,
    field: (name) => ({
      name,
      value: values[name],
      onChange: (value) => set(name, value),
      error: errors[name] ?? null,
    }),
    check: (name) => ({
      name,
      checked: Boolean(values[name]),
      onChange: (value) => set(name, value as V[typeof name]),
      error: errors[name] ?? null,
    }),
    submit,
  };
}

export interface FormProps<V> {
  form: FormState<V>;
  children: ReactNode;
  /** The action in words: "Create project". */
  submitLabel: string;
  onCancel?: () => void;
  cancelLabel?: string;
  /** Why the form cannot be sent now. */
  blockedReason?: string | null;
}

/**
 * Checks the fields, moves the focus to the first wrong one, shows what the
 * engine refused, and tells the dialog around it about unsaved changes.
 */
export function Form<V>(props: FormProps<V>) {
  const { form, children, submitLabel, onCancel, cancelLabel = 'Cancel', blockedReason } = props;
  const ref = useRef<HTMLFormElement>(null);
  // Not while it saves, so that `onSubmit` may open the next screen itself.
  useUnsavedChanges(form.dirty && !form.busy);
  const wrong = Object.values(form.errors).filter(Boolean).length;

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (blockedReason) return;
    const saved = await form.submit();
    if (!saved) {
      // After React has marked the fields.
      requestAnimationFrame(() => {
        ref.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
      });
    }
  }

  return (
    <form ref={ref} className="nx-form" noValidate onSubmit={(event) => void handleSubmit(event)}>
      <div className="nx-form-fields">{children}</div>
      <div role="alert">
        {wrong > 0 && (
          <Notice
            tone="bad"
            title={`${plural(wrong, 'field needs', 'fields need')} your attention.`}
          />
        )}
      </div>
      {form.problem && <ErrorState problem={form.problem} compact />}
      <div className="nx-form-buttons">
        {onCancel && <Button onClick={onCancel}>{cancelLabel}</Button>}
        <Button
          type="submit"
          variant="primary"
          busy={form.busy}
          blockedReason={blockedReason ?? null}
        >
          {submitLabel}
        </Button>
      </div>
    </form>
  );
}
