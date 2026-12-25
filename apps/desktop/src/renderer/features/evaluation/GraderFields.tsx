/** The form of one grader. The engine says which settings each kind has. */
import {
  Button,
  CheckboxField,
  Icon,
  Notice,
  parseNumber,
  SelectField,
  TextAreaField,
  TextField,
} from '@nexgile/ui';
import type { GraderBody, GraderKind, GraderSetting } from './data';

type Settings = NonNullable<GraderBody['settings']>;
type Value = Settings[string];

/** While someone types, numbers stay text. `finishGrader` turns them into numbers. */
export interface DraftGrader {
  id: string;
  kind: string;
  name: string;
  settings: Record<string, Value>;
}

export function newGrader(kind: string, taken: ReadonlyArray<{ id: string }> = []): DraftGrader {
  let number = 1;
  while (taken.some((grader) => grader.id === `${kind}-${number}`)) number += 1;
  return { id: `${kind}-${number}`, kind, name: '', settings: {} };
}

/** The grader as the engine wants it. A number that cannot be read stays text, and the
 * engine then names the setting. */
export function finishGrader(draft: DraftGrader, kinds: readonly GraderKind[]): GraderBody {
  const known = kinds.find((kind) => kind.kind === draft.kind)?.settings ?? [];
  const settings: Settings = {};
  for (const setting of known) {
    const value = draft.settings[setting.name];
    if (value === undefined || value === '') continue;
    settings[setting.name] =
      setting.kind === 'number' && typeof value === 'string'
        ? (parseNumber(value) ?? value)
        : value;
  }
  return { id: draft.id, kind: draft.kind, name: draft.name, settings };
}

export interface GraderFieldsProps {
  kinds: readonly GraderKind[];
  value: DraftGrader;
  onChange: (value: DraftGrader) => void;
}

export function GraderFields({ kinds, value, onChange }: GraderFieldsProps) {
  const kind = kinds.find((entry) => entry.kind === value.kind);
  const newer = kinds.find((entry) => entry.kind === kind?.newer_kind);
  const kept = (next: GraderKind) =>
    Object.fromEntries(
      Object.entries(value.settings).filter(([name]) =>
        next.settings?.some((setting) => setting.name === name),
      ),
    );
  return (
    <div className="nx-form-fields">
      <SelectField
        label="Kind of grader"
        value={value.kind}
        options={kinds.map((entry) => ({ value: entry.kind, label: entry.label }))}
        onChange={(kind) => onChange({ id: value.id, name: value.name, kind, settings: {} })}
      />
      {kind && (
        <p className="nx-hint">
          <Icon name="stateInfo" /> {kind.use_for}
        </p>
      )}
      {newer && (
        <Notice
          tone="info"
          title={`${newer.label} is there.`}
          action={
            <Button onClick={() => onChange({ ...value, kind: newer.kind, settings: kept(newer) })}>
              Use the newer version
            </Button>
          }
        >
          Settings with the same name stay as they are.
        </Notice>
      )}
      {(kind?.settings ?? []).map((setting) => (
        <SettingField
          key={setting.name}
          setting={setting}
          value={value.settings[setting.name]}
          onChange={(next) =>
            onChange({ ...value, settings: { ...value.settings, [setting.name]: next } })
          }
        />
      ))}
    </div>
  );
}

interface SettingFieldProps {
  setting: GraderSetting;
  value: Value | undefined;
  onChange: (value: Value) => void;
}

function SettingField({ setting, value, onChange }: SettingFieldProps) {
  const shown = value ?? setting.default ?? '';
  const common = {
    label: setting.label,
    optional: !setting.required,
    ...(setting.help ? { hint: setting.help } : {}),
  };
  switch (setting.kind) {
    case 'switch':
      return (
        <CheckboxField
          label={setting.label}
          {...(setting.help ? { hint: setting.help } : {})}
          checked={shown === true}
          onChange={onChange}
        />
      );
    case 'choice':
      return (
        <SelectField
          {...common}
          optional={false}
          value={String(shown)}
          options={Object.entries(setting.choices ?? {}).map(([key, label]) => ({
            value: key,
            label,
          }))}
          onChange={onChange}
        />
      );
    case 'long_text':
    case 'code':
    case 'json':
      return (
        <TextAreaField
          {...common}
          rows={setting.kind === 'long_text' ? 3 : 8}
          spellCheck={setting.kind === 'long_text'}
          value={String(shown)}
          onChange={onChange}
        />
      );
    case 'number':
      return (
        <TextField
          {...common}
          inputMode="decimal"
          autoComplete="off"
          value={String(shown)}
          onChange={onChange}
        />
      );
    default:
      return <TextField {...common} value={String(shown)} onChange={onChange} />;
  }
}
