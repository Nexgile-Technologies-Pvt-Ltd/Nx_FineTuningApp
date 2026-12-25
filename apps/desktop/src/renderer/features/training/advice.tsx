/** What the engine recommends for the chosen data: the method, each setting, why, and from where. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  type FormState,
  Icon,
  Notice,
  toProblem,
  type Problem,
} from '@nexgile/ui';
import { type ReactNode, useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';
import {
  FIELD,
  fieldsOf,
  follow,
  type LaunchValues,
  MOST_CANDIDATES,
  type SettingName,
  suggestedValues,
  toNumber,
} from './choices';
import type { Options, Recommendation, SettingAdvice } from './data';
import { fieldName, settingValue } from './words';

export interface Advice {
  now: Recommendation;
  /** What changed by itself, because the data, the models or the computer changed. */
  followed: readonly string[];
  problem: Problem | null;
}

/** Fields that others depend on. */
const LEADING = ['rank', 'batch_size'] as const;

/**
 * Asks again when the data, the models or the target change, and when a setting changes that
 * others depend on. In the first case the settings that nobody has touched follow, and the
 * screen says so. In the second case nothing changes by itself: the new values are only offered.
 */
export function useAdvice(
  options: Options,
  form: FormState<LaunchValues>,
  place: { projectId: string; lineId: string },
  /** The form began with the values of another run. They stay, and the advice comes later. */
  isPrefilled = false,
): Advice {
  const { values } = form;
  const [advice, setAdvice] = useState<Advice>({
    now: options.recommendation,
    followed: [],
    problem: null,
  });
  const latest = useRef({ form, advice });
  latest.current = { form, advice };

  const about = JSON.stringify({
    dataset_version_id: values.dataset || null,
    preference_version_id: values.preferences || null,
    method: values.dataset ? values.method : null,
    preference_method: values.preferences ? values.pairs_method : null,
    adapter_type: options.begin ? null : values.tuning,
    model_ids: values.models.slice(0, MOST_CANDIDATES),
    target_id: values.target,
    start_from: options.begin && {
      run_id: options.begin.run_id,
      adapter_digest: options.begin.adapter_digest,
    },
  });
  const base = suggestedValues(advice.now);
  const changed = JSON.stringify(
    Object.fromEntries(
      LEADING.filter((name) => values[name] !== base[name] && toNumber(values[name]) !== null).map(
        (name) => [FIELD[name], toNumber(values[name])],
      ),
    ),
  );
  // The options came with the advice for the first choices.
  const known = useRef(isPrefilled ? null : { about, changed });
  const { projectId, lineId } = place;

  useEffect(() => {
    if (known.current?.about === about && known.current.changed === changed) return undefined;
    const controller = new AbortController();
    const ask = async () => {
      try {
        const now = await unwrap(
          engine.POST('/api/v1/training/recommendation', {
            body: {
              project_id: projectId,
              line_id: lineId,
              ...JSON.parse(about),
              changed: JSON.parse(changed),
            },
            signal: controller.signal,
          }),
        );
        if (controller.signal.aborted) return;
        const { form: open, advice: before } = latest.current;
        const newData = known.current !== null && known.current.about !== about;
        known.current = { about, changed };
        const steps = newData
          ? follow(open.values, suggestedValues(before.now), suggestedValues(now))
          : [];
        for (const { name, to } of steps) open.set(name, to);
        const followed = steps
          .filter(({ from }) => from !== '')
          .map(({ name, from, to }) => `${settingName(name, now)} from ${from} to ${to}`);
        setAdvice({ now, followed: newData ? followed : before.followed, problem: null });
      } catch (error) {
        if (!controller.signal.aborted) setAdvice((old) => ({ ...old, problem: toProblem(error) }));
      }
    };
    const timer = setTimeout(() => void ask(), 200);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [about, changed, projectId, lineId]);

  return advice;
}

export function Source({ source }: { source: SettingAdvice['source'] }) {
  if (source === null) return <span>Our own choice.</span>;
  return (
    <a href={source.url} target="_blank" rel="noreferrer">
      {source.name}
    </a>
  );
}

/** Which method fits the data, or what the data lacks. */
export function MethodCard({ advice }: { advice: Advice }) {
  const { methods, missing, notes, cautions } = advice.now;
  return (
    <section className="tr-method" aria-label="What fits this data">
      <h3>What fits this data</h3>
      {missing && (
        <Notice tone="warn" title={missing.detail}>
          {missing.next_step}
        </Notice>
      )}
      {methods.map((method) => (
        <p key={method.method}>
          <strong>{method.name}.</strong> {method.why} <Source source={method.source} />
        </p>
      ))}
      {cautions.map((caution) => (
        <Notice key={caution.warning} tone="warn" title="Continued pretraining and facts">
          {caution.warning} {caution.source && <Source source={caution.source} />}
        </Notice>
      ))}
      {notes.map((note) => (
        <p key={note} className="nx-hint">
          {note}
        </p>
      ))}
      <div role="status">
        {advice.followed.length > 0 && (
          <p>Your new choices changed these settings: {advice.followed.join(', ')}.</p>
        )}
      </div>
      {advice.problem && (
        <Notice tone="warn" title="The recommendation cannot be read now">
          {advice.problem.detail} The settings below stay as they are.
        </Notice>
      )}
    </section>
  );
}

/** A setting of the second part has a name of its own only when there are two parts. */
const settingName = (name: SettingName, advice: Recommendation) =>
  fieldName(fieldsOf(advice)[name] ?? FIELD[name]);

const adviceFor = (advice: Advice, name: SettingName) =>
  advice.now.settings.find((it) => it.field === fieldsOf(advice.now)[name]);

/** One setting with its reason. Offers the recommended value when another one is in the field. */
export function Setting(props: {
  name: SettingName;
  advice: Advice;
  form: FormState<LaunchValues>;
  /** Gets what the setting does. */
  children: (what: string) => ReactNode;
}) {
  const { name, advice, form } = props;
  const found = adviceFor(advice, name);
  if (!found) return <div>{props.children('')}</div>;
  const suggested = suggestedValues(advice.now)[name] ?? '';
  const isOther = String(form.values[name]) !== suggested;
  const range = outside(found, name, String(form.values[name]));
  return (
    <div className="tr-setting">
      {props.children(found.what)}
      {range && (
        <p className="tr-unusual">
          <Icon name="stateWarn" />
          <span>Outside the safe range, {range}. The plan asks you to confirm it.</span>
        </p>
      )}
      <p className="nx-hint">
        {isOther && <strong>Suggested: </strong>}
        {found.why} <Source source={found.source} />
      </p>
      {isOther && (
        <div>
          <Button size="small" onClick={() => form.set(name, suggested as never)}>
            Use {settingValue(found.field, found.value)}{' '}
            <span className="nx-sr">for {fieldName(found.field)}</span>
          </Button>
        </div>
      )}
    </div>
  );
}

function outside(advice: SettingAdvice, name: SettingName, text: string): string | null {
  const { safe_low: low, safe_high: high, field } = advice;
  const typed = toNumber(text);
  if (low == null || high == null || typed === null) return null;
  const value = name === 'warmup' || name === 'dropout' ? typed / 100 : typed;
  if (value >= low && value <= high) return null;
  return `${settingValue(field, low)} to ${settingValue(field, high)}`;
}

/** Puts every recommended value back. */
export function UseAll({ advice, form }: { advice: Advice; form: FormState<LaunchValues> }) {
  const suggested = Object.entries(suggestedValues(advice.now)) as [SettingName, string][];
  const others = suggested.filter(([name, value]) => String(form.values[name]) !== value);
  if (others.length < 2) return null;
  return (
    <div>
      <Button
        size="small"
        onClick={() => {
          for (const [name, value] of others) form.set(name, value as never);
        }}
      >
        Use all {others.length} suggestions
      </Button>
    </div>
  );
}

/**
 * For a start without a plan: a run file or a fork. When the engine refuses values outside their
 * safe range, it names their fields, and this offers to start with them all the same.
 */
export function useUnusual() {
  const [fields, setFields] = useState<readonly string[]>([]);
  const [isFine, setIsFine] = useState(false);
  return {
    confirmed: isFine ? [...fields] : [],
    /** Call it with every error of the start. */
    notice: (error: unknown) => {
      const { code, detail } = toProblem(error);
      if (code !== 'training.unusual_value') return;
      setFields([...detail.matchAll(/\(`([^`]+)`\)/g)].map(([, field]) => field ?? ''));
      setIsFine(false);
    },
    question: fields.length > 0 && (
      <CheckboxField
        label="Start with these values anyway"
        hint={`Outside their safe range: ${fields.map(fieldName).join(', ')}.`}
        checked={isFine}
        onChange={setIsFine}
      />
    ),
  };
}
