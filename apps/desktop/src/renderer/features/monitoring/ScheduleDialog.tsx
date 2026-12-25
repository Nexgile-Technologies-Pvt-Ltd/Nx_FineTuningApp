/** When a model line is checked. Turning the checks off needs a reason that stays visible. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  Dialog,
  Form,
  NumberField,
  parseNumber,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import { dayOptions, type Schedule, type Watch } from './words';

const EVERY: ReadonlyArray<{ value: Schemas['CheckEvery']; label: string }> = [
  { value: 'hour', label: 'Every hour' },
  { value: 'six_hours', label: 'Every six hours' },
  { value: 'day', label: 'Every day' },
  { value: 'week', label: 'Every week' },
];
/** The engine refuses what is outside, too. */
const SHORTEST = 5;
const LONGEST = 48 * 60;
const OF_THE_RELEASE = 'release';

interface ScheduleDialogProps {
  watch: Watch;
  onClose: () => void;
  onSaved: (watch: Watch) => void;
}

export function ScheduleDialog({ watch, onClose, onSaved }: ScheduleDialogProps) {
  const { schedule, line_id } = watch;
  const testSets = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/monitoring/lines/{line_id}/test-sets', {
          params: { path: { line_id } },
          signal,
        }),
      ),
    [line_id],
  );
  const form = useForm({
    initial: {
      every: schedule.every ?? 'day',
      at: schedule.at ?? '02:00',
      weekday: String(schedule.weekday ?? 0),
      test_set_id: schedule.test_set_id ?? OF_THE_RELEASE,
      time_limit_minutes: String(schedule.time_limit_minutes ?? 240),
      is_on: schedule.is_on ?? true,
      off_reason: schedule.off_reason ?? '',
    },
    validate: (values) => {
      const minutes = parseNumber(values.time_limit_minutes);
      return {
        at: hasTime(values.every) && !values.at ? 'Choose a time.' : null,
        time_limit_minutes:
          minutes === null || !Number.isInteger(minutes) || minutes < SHORTEST || minutes > LONGEST
            ? `Enter whole minutes, from ${SHORTEST} to ${LONGEST}.`
            : null,
        off_reason:
          values.is_on || values.off_reason.trim()
            ? null
            : 'Write why. Without checks nobody notices when the model gets worse.',
      };
    },
    onSubmit: async (values) => {
      const body = {
        every: values.every,
        at: values.at,
        weekday: Number(values.weekday),
        test_set_id: values.test_set_id === OF_THE_RELEASE ? null : values.test_set_id,
        time_limit_minutes: parseNumber(values.time_limit_minutes) ?? 0,
        is_on: values.is_on,
        off_reason: values.is_on ? null : values.off_reason.trim(),
      } satisfies Schedule;
      onSaved(
        await unwrap(
          engine.PUT('/api/v1/monitoring/lines/{line_id}/schedule', {
            params: { path: { line_id } },
            body,
          }),
        ),
      );
    },
  });
  const { values } = form;
  const choices = testSets.status === 'ready' ? testSets.data : [];
  return (
    <Dialog open title={`Checks of ${watch.line_name}`} onClose={onClose}>
      <Form form={form} submitLabel="Save the schedule" onCancel={onClose}>
        <CheckboxField label="Check the live versions on a schedule" {...form.check('is_on')} />
        {values.is_on ? (
          <>
            <SelectField label="How often" options={EVERY} {...form.field('every')} />
            {values.every === 'week' && (
              <SelectField label="Day" options={dayOptions} {...form.field('weekday')} />
            )}
            {hasTime(values.every) && (
              <TextField
                label="Time"
                type="time"
                hint="By the clock of the computer on which the engine runs. The app has to be open then."
                {...form.field('at')}
              />
            )}
            <SelectField
              label="Test set"
              hint="Every check runs the whole open part of it. The blind part is never used."
              options={[
                { value: OF_THE_RELEASE, label: 'The one that the release was decided with' },
                ...choices.map((it) => ({
                  value: it.id,
                  label: `${it.name}, version ${it.version} (${it.cases} cases)`,
                })),
              ]}
              {...form.field('test_set_id')}
            />
            {testSets.status === 'error' && <p role="alert">{testSets.problem.detail}</p>}
            <NumberField
              label="Longest time for one check"
              unit="minutes"
              hint="A check that takes longer is stopped, and you get an alert that it did not run."
              {...form.field('time_limit_minutes')}
            />
          </>
        ) : (
          <TextAreaField
            label="Why are the checks turned off?"
            hint="It is shown on the screen until they are on again."
            maxLength={2000}
            {...form.field('off_reason')}
          />
        )}
      </Form>
    </Dialog>
  );
}

const hasTime = (every: Schemas['CheckEvery']) => every === 'day' || every === 'week';
