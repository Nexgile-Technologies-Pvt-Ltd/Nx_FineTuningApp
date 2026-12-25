/** Goals for each category, limits for made-up rows and refusals, and words for “no answer”. */
import {
  announce,
  Form,
  NumberField,
  parseNumber,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { lines, type Mix, saveMix } from './api';

/** The number in a field when it is a whole number from `from` to `to`. */
function whole(text: string, from: number, to: number): number | null {
  const found = parseNumber(text);
  return found !== null && Number.isInteger(found) && found >= from && found <= to ? found : null;
}

export const LIMITS = [
  { name: 'most_made_up', label: 'Made-up rows, at most', hint: 'Above it, the app warns.' },
  {
    name: 'most_unanswered',
    label: 'Questions without an answer, at most',
    hint: 'Above it, a version cannot be frozen.',
  },
  {
    name: 'most_refusals',
    label: 'Refusals, at most',
    hint: 'Above it, a version cannot be frozen.',
  },
] as const;

export function GoalsForm(props: {
  versionId: string;
  mix: Mix;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { settings } = props.mix.plan;
  const names = props.mix.categories.flatMap((it) => (it.name === null ? [] : [it.name]));
  const goals = settings.goals ?? {};
  const wrongNumber = 'Enter a whole number of 0 or more.';
  const goalOf = (text: string) => whole(text, 0, 1_000_000);
  const form = useForm<Record<string, string>>({
    initial: {
      goal: String(settings.goal),
      new_name: '',
      new_goal: '',
      wordings: settings.wordings.join('\n'),
      ...Object.fromEntries(LIMITS.map((it) => [it.name, String(settings[it.name])])),
      ...Object.fromEntries(
        names.map((name) => [`goal of ${name}`, name in goals ? String(goals[name]) : '']),
      ),
    },
    validate: (values) => ({
      goal: goalOf(values.goal ?? '') === null ? wrongNumber : null,
      new_goal:
        values.new_name?.trim() && goalOf(values.new_goal ?? '') === null ? wrongNumber : null,
      new_name:
        !values.new_name?.trim() && values.new_goal?.trim()
          ? 'Enter the name of the category.'
          : null,
      ...Object.fromEntries(
        LIMITS.map((it) => [
          it.name,
          whole(values[it.name] ?? '', 0, 100) === null
            ? 'Enter a whole number from 0 to 100.'
            : null,
        ]),
      ),
      ...Object.fromEntries(
        names.map((name) => {
          const typed = values[`goal of ${name}`]?.trim() ?? '';
          return [`goal of ${name}`, typed && goalOf(typed) === null ? wrongNumber : null];
        }),
      ),
    }),
    onSubmit: async (values) => {
      const own = names.flatMap((name) => {
        const typed = goalOf(values[`goal of ${name}`] ?? '');
        return typed === null ? [] : [[name, typed] as const];
      });
      const more = values.new_name?.trim();
      await saveMix(props.versionId, {
        ...settings,
        goal: goalOf(values.goal ?? '') ?? settings.goal,
        goals: {
          ...Object.fromEntries(own),
          ...(more && { [more]: goalOf(values.new_goal ?? '') ?? settings.goal }),
        },
        most_made_up: whole(values.most_made_up ?? '', 0, 100) ?? settings.most_made_up,
        most_unanswered: whole(values.most_unanswered ?? '', 0, 100) ?? settings.most_unanswered,
        most_refusals: whole(values.most_refusals ?? '', 0, 100) ?? settings.most_refusals,
        wordings: lines(values.wordings ?? ''),
      });
      announce('The goals are saved.');
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save goals" onCancel={props.onCancel}>
      <NumberField
        label="Answers for each category"
        hint="Refusals and questions without an answer do not count."
        {...form.field('goal')}
        value={form.values.goal ?? ''}
      />
      {names.length > 0 && (
        <fieldset className="nx-field nx-fieldset">
          <legend className="nx-label">Another goal for one category</legend>
          <div className="nx-hint">Leave a field empty to use the goal above.</div>
          <div className="ds-choices">
            {names.map((name) => (
              <NumberField
                key={name}
                label={name}
                optional
                {...form.field(`goal of ${name}`)}
                value={form.values[`goal of ${name}`] ?? ''}
              />
            ))}
          </div>
        </fieldset>
      )}
      <fieldset className="nx-field nx-fieldset">
        <legend className="nx-label">A category without documents so far</legend>
        <div className="nx-hint">The table then shows that its documents are missing.</div>
        <div className="ds-choices">
          <TextField
            label="Name"
            optional
            maxLength={200}
            {...form.field('new_name')}
            value={form.values.new_name ?? ''}
          />
          <NumberField
            label="Goal"
            optional
            {...form.field('new_goal')}
            value={form.values.new_goal ?? ''}
          />
        </div>
      </fieldset>
      <div className="ds-shares">
        {LIMITS.map((it) => (
          <NumberField
            key={it.name}
            label={it.label}
            hint={it.hint}
            unit="%"
            {...form.field(it.name)}
            value={form.values[it.name] ?? ''}
          />
        ))}
      </div>
      <TextAreaField
        label="How the model says that the documents have no answer"
        hint="One sentence on each line, and they take turns. Leave it empty for the words of the app, in the language of the document."
        optional
        {...form.field('wordings')}
        value={form.values.wordings ?? ''}
      />
    </Form>
  );
}
