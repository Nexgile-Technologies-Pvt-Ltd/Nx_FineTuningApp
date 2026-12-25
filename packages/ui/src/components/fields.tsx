import { useId, type ComponentProps, type ReactNode } from 'react';

import { cx } from '../lib/cx';
import { Icon } from './Icon';

interface CommonProps {
  label: string;
  /** Help that is always shown. Do not put help in a placeholder: it vanishes. */
  hint?: ReactNode;
  /** What is wrong and how to put it right: "Enter a number above 0." */
  error?: string | null | undefined;
  /** Everything else is required, so only optional fields are marked. */
  optional?: boolean;
  /** Keeps the label for screen readers only. For a search box or a table filter. */
  hideLabel?: boolean;
}

interface Parts {
  id: string;
  describedBy: string | undefined;
  invalid: true | undefined;
}

function Frame(
  props: CommonProps & { className?: string | undefined; children: (parts: Parts) => ReactNode },
) {
  const { label, hint, error, optional, hideLabel, className, children } = props;
  const id = useId();
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const describedBy = cx(hint !== undefined && hintId, Boolean(error) && errorId) || undefined;
  return (
    <div className={cx('nx-field', error && 'nx-field-wrong', className)}>
      <label className={hideLabel ? 'nx-sr' : 'nx-label'} htmlFor={id}>
        {label}
        {optional && <span className="nx-optional"> (optional)</span>}
      </label>
      {hint !== undefined && (
        <div className="nx-hint" id={hintId}>
          {hint}
        </div>
      )}
      {children({ id, describedBy, invalid: error ? true : undefined })}
      <FieldError id={errorId} error={error} />
    </div>
  );
}

function FieldError(props: { id: string; error: string | null | undefined }) {
  if (!props.error) return null;
  return (
    <div className="nx-field-error" id={props.id}>
      <Icon name="stateBad" />
      <span>{props.error}</span>
    </div>
  );
}

type Native<T extends 'input' | 'textarea' | 'select'> = Omit<
  ComponentProps<T>,
  'value' | 'onChange' | 'id' | 'defaultValue' | 'size'
>;

export interface TextFieldProps extends CommonProps, Native<'input'> {
  value: string;
  onChange: (value: string) => void;
  /** Shown after the box, for example "tokens". */
  unit?: string;
}

/** `dir="auto"` lets a name in Arabic or Hebrew run from right to left. */
export function TextField(props: TextFieldProps) {
  const { label, hint, error, optional, hideLabel, value, onChange, unit, className, ...rest } =
    props;
  return (
    <Frame {...{ label, hint, error, optional, hideLabel, className }}>
      {({ id, describedBy, invalid }) => (
        <div className="nx-input-row">
          <input
            dir="auto"
            {...rest}
            id={id}
            className="nx-input"
            value={value}
            aria-describedby={describedBy}
            aria-invalid={invalid}
            onChange={(event) => onChange(event.target.value)}
          />
          {unit && <span className="nx-unit">{unit}</span>}
        </div>
      )}
    </Frame>
  );
}

/**
 * A number that is kept as the text the user typed. Turn it into a number with
 * `parseNumber` when the form is checked, so that "1e" or "-" is never lost
 * while someone is still typing.
 */
export function NumberField(props: TextFieldProps) {
  return <TextField inputMode="decimal" autoComplete="off" {...props} dir="ltr" />;
}

/** Understands 1234.5, 1,234.5 and 1 234.5. Returns null for anything else. */
export function parseNumber(text: string): number | null {
  const plain = text.trim().replace(/[\s\u00a0\u202f]/g, '');
  if (!/^[-+]?(\d{1,3}(,\d{3})+|\d+)?(\.\d+)?$/.test(plain) || !/\d/.test(plain)) return null;
  return Number(plain.replaceAll(',', ''));
}

export function SearchField(props: Omit<TextFieldProps, 'hint' | 'unit' | 'optional'>) {
  return <TextField type="search" hideLabel autoComplete="off" {...props} />;
}

export interface TextAreaFieldProps extends CommonProps, Native<'textarea'> {
  value: string;
  onChange: (value: string) => void;
}

export function TextAreaField(props: TextAreaFieldProps) {
  const { label, hint, error, optional, hideLabel, value, onChange, className, ...rest } = props;
  return (
    <Frame {...{ label, hint, error, optional, hideLabel, className }}>
      {({ id, describedBy, invalid }) => (
        <textarea
          dir="auto"
          rows={4}
          {...rest}
          id={id}
          className="nx-input nx-textarea"
          value={value}
          aria-describedby={describedBy}
          aria-invalid={invalid}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
    </Frame>
  );
}

export interface Option<V extends string = string> {
  value: V;
  label: string;
  /** Why this option cannot be chosen now. It is shown beside the option. */
  blockedReason?: string;
}

export interface SelectFieldProps<V extends string> extends CommonProps, Native<'select'> {
  value: V | '';
  onChange: (value: V) => void;
  options: ReadonlyArray<Option<V>>;
  /** The first line while nothing is chosen, for example "Choose a project". */
  placeholder?: string;
}

export function SelectField<V extends string>(props: SelectFieldProps<V>) {
  const {
    label,
    hint,
    error,
    optional,
    hideLabel,
    value,
    onChange,
    options,
    placeholder,
    className,
    ...rest
  } = props;
  return (
    <Frame {...{ label, hint, error, optional, hideLabel, className }}>
      {({ id, describedBy, invalid }) => (
        <span className="nx-select">
          <select
            {...rest}
            id={id}
            className="nx-input"
            value={value}
            aria-describedby={describedBy}
            aria-invalid={invalid}
            onChange={(event) => onChange(event.target.value as V)}
          >
            {placeholder !== undefined && (
              <option value="" disabled>
                {placeholder}
              </option>
            )}
            {options.map((option) => (
              <option
                key={option.value}
                value={option.value}
                disabled={option.blockedReason !== undefined}
              >
                {option.blockedReason === undefined
                  ? option.label
                  : `${option.label} (${option.blockedReason})`}
              </option>
            ))}
          </select>
          <Icon name="chevronDown" />
        </span>
      )}
    </Frame>
  );
}

export interface CheckboxFieldProps extends Omit<CommonProps, 'hideLabel' | 'optional'> {
  checked: boolean;
  onChange: (checked: boolean) => void;
  name?: string;
  /** Some, but not all, of the things below it are chosen. */
  mixed?: boolean;
}

export function CheckboxField(props: CheckboxFieldProps) {
  const { label, hint, error, checked, onChange, mixed, name } = props;
  const id = useId();
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  return (
    <div className={cx('nx-field', error && 'nx-field-wrong')}>
      <div className="nx-check">
        <input
          id={id}
          name={name}
          type="checkbox"
          checked={checked}
          ref={(element) => {
            if (element) element.indeterminate = Boolean(mixed);
          }}
          aria-describedby={
            cx(hint !== undefined && hintId, Boolean(error) && errorId) || undefined
          }
          aria-invalid={error ? true : undefined}
          onChange={(event) => onChange(event.target.checked)}
        />
        <label htmlFor={id}>{label}</label>
      </div>
      {hint !== undefined && (
        <div className="nx-hint nx-check-hint" id={hintId}>
          {hint}
        </div>
      )}
      <FieldError id={errorId} error={error} />
    </div>
  );
}

export interface RadioFieldProps<V extends string> extends CommonProps {
  value: V | '';
  onChange: (value: V) => void;
  options: ReadonlyArray<Option<V> & { hint?: ReactNode }>;
  /** Side by side, for two to four short options. */
  inline?: boolean;
}

export function RadioField<V extends string>(props: RadioFieldProps<V>) {
  const { label, hint, error, optional, hideLabel, value, onChange, options, inline } = props;
  const id = useId();
  const describedBy = cx(hint !== undefined && `${id}-hint`, Boolean(error) && `${id}-error`);
  return (
    <fieldset
      className={cx('nx-field', 'nx-fieldset', error && 'nx-field-wrong')}
      aria-describedby={describedBy || undefined}
    >
      <legend className={hideLabel ? 'nx-sr' : 'nx-label'}>
        {label}
        {optional && <span className="nx-optional"> (optional)</span>}
      </legend>
      {hint !== undefined && (
        <div className="nx-hint" id={`${id}-hint`}>
          {hint}
        </div>
      )}
      <div className={cx('nx-radios', inline && 'nx-radios-inline')}>
        {options.map((option, index) => {
          const optionId = `${id}-${index}`;
          const note = option.blockedReason ?? option.hint;
          return (
            <div key={option.value}>
              <div className="nx-check">
                <input
                  id={optionId}
                  type="radio"
                  name={id}
                  value={option.value}
                  checked={value === option.value}
                  disabled={option.blockedReason !== undefined}
                  aria-describedby={note !== undefined ? `${optionId}-note` : undefined}
                  onChange={() => onChange(option.value)}
                />
                <label htmlFor={optionId}>{option.label}</label>
              </div>
              {note !== undefined && (
                <div className="nx-hint nx-check-hint" id={`${optionId}-note`}>
                  {note}
                </div>
              )}
            </div>
          );
        })}
      </div>
      <FieldError id={`${id}-error`} error={error} />
    </fieldset>
  );
}
