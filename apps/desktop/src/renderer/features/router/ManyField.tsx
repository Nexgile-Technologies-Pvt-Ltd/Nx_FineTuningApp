/** Several choices from a list. */
import { CheckboxField } from '@nexgile/ui';

export function ManyField(props: {
  label: string;
  hint?: string;
  options: ReadonlyArray<{ value: string; label: string }>;
  value: readonly string[];
  onChange: (value: string[]) => void;
}) {
  const { label, hint, options, value, onChange } = props;
  // A value that is gone from the list still stands in the policy. It has to be seen to be removed.
  const gone = value.filter((one) => !options.some((option) => option.value === one));
  const all = [...options, ...gone.map((one) => ({ value: one, label: `${one} (not there)` }))];
  return (
    <fieldset className="nx-field nx-fieldset">
      <legend className="nx-label">{label}</legend>
      {hint && <div className="nx-hint">{hint}</div>}
      {all.map((option) => (
        <CheckboxField
          key={option.value}
          label={option.label}
          checked={value.includes(option.value)}
          onChange={(checked) =>
            onChange(
              checked ? [...value, option.value] : value.filter((one) => one !== option.value),
            )
          }
        />
      ))}
    </fieldset>
  );
}
