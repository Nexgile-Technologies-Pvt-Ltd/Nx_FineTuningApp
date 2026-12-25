/** Who hears about what, and when. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  Form,
  type FormErrors,
  type FormState,
  type Loadable,
  Notice,
  type Option,
  RadioField,
  SelectField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { engine } from '../../../app/engine';
import { useOpenProject } from '../../../app/projects';
import {
  ABOUT,
  ABOUTS,
  type About,
  type Channel,
  KIND,
  looksLikeEmail,
  ownTimeZone,
  type Rule,
  timeZones,
} from './words';

type Draft = Schemas['MessageRuleDraft'];
type People = Schemas['MessagePeople'];

type Values = Record<About, boolean> & {
  channel_id: string;
  /** Empty stands for every project. */
  project_id: string;
  person_id: string;
  person_name: string;
  address: string;
  timing: 'now' | 'daily';
  has_quiet: boolean;
  quiet_from: string;
  quiet_until: string;
  summary_at: string;
  time_zone: string;
  is_on: boolean;
};

const EVERY = 'every';

export function RuleForm(props: {
  rule: Rule | null;
  channels: readonly Channel[];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { rule, channels, onSaved, onCancel } = props;
  const { projects } = useOpenProject();
  const form: FormState<Values> = useForm<Values>({
    initial: start(rule, channels),
    validate: (values) => check(values, isMail(values, channels), hasList(people)),
    onSubmit: async (values) => {
      const body = draftOf(values, isMail(values, channels));
      if (rule) {
        await unwrap(
          engine.PUT('/api/v1/projects/messages/rules/{rule_id}', {
            params: { path: { rule_id: rule.id } },
            body,
          }),
        );
      } else await unwrap(engine.POST('/api/v1/projects/messages/rules', { body }));
      onSaved();
    },
  });
  const { values } = form;
  const projectId = values.project_id === EVERY ? null : values.project_id;
  const people = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/messages/people', {
          params: { query: projectId ? { project_id: projectId } : {} },
          signal,
        }),
      ),
    [projectId],
  );
  const known = projects?.status === 'ready' ? projects.data : [];

  return (
    <Form form={form} submitLabel={rule ? 'Save' : 'Add the rule'} onCancel={onCancel}>
      <fieldset className="nx-field nx-fieldset">
        <legend className="nx-label">Tell about</legend>
        {ABOUTS.map((about, index) => (
          <CheckboxField
            key={about}
            label={ABOUT[about].label}
            hint={ABOUT[about].hint}
            {...form.check(about)}
            error={index === 0 ? form.errors.approval : null}
            onChange={(checked) => {
              form.set(about, checked as Values[About]);
              // The error about all four stands at the first one.
              form.set('approval', about === 'approval' ? checked : values.approval);
            }}
          />
        ))}
      </fieldset>
      <SelectField
        label="Project"
        options={[
          { value: EVERY, label: 'Every project' },
          ...known
            .filter((one) => (!one.archived && !one.sample) || one.id === values.project_id)
            .map((one) => ({ value: one.id, label: one.name })),
        ]}
        {...form.field('project_id')}
      />
      <SelectField
        label="Channel"
        options={channels.map((one) => ({
          value: one.id,
          label: `${one.name} (${KIND[one.kind]})`,
        }))}
        placeholder="Choose a channel"
        {...form.field('channel_id')}
      />
      {isMail(values, channels) && <Receiver form={form} people={people} />}
      <RadioField<Values['timing']>
        label="When"
        options={[
          {
            value: 'now',
            label: 'At once',
            hint: 'After about a minute, and at most every 10 minutes. What happens in between goes into one message.',
          },
          { value: 'daily', label: 'One summary a day', hint: 'Only when something happened.' },
        ]}
        {...form.field('timing')}
      />
      {values.timing === 'daily' ? (
        <TextField label="Time of the summary" type="time" {...form.field('summary_at')} />
      ) : (
        <CheckboxField
          label="Quiet hours"
          hint="What happens then is sent when they are over."
          {...form.check('has_quiet')}
        />
      )}
      {values.timing === 'now' && values.has_quiet && (
        <div className="projects-hours">
          <TextField label="Quiet from" type="time" {...form.field('quiet_from')} />
          <TextField label="Quiet until" type="time" {...form.field('quiet_until')} />
        </div>
      )}
      <SelectField
        label="Time zone"
        hint="For the times in the messages too."
        options={timeZones(values.time_zone).map((zone) => ({ value: zone, label: zone }))}
        {...form.field('time_zone')}
      />
      {rule && (
        <CheckboxField
          label="Use this rule"
          hint="While it is off, nothing is sent for it."
          {...form.check('is_on')}
        />
      )}
    </Form>
  );
}

function Receiver(props: { form: FormState<Values>; people: Loadable<People> }) {
  const { form, people } = props;
  if (people.status === 'loading') return <p className="nx-hint">Asking for the people…</p>;
  if (people.status !== 'ready') {
    return (
      <Notice tone="bad" title="The list of people did not arrive">
        Close this form, and try again.
      </Notice>
    );
  }
  if (people.data.has_list) {
    return (
      <SelectField
        label="Person"
        hint="Only people who may see the project now. Whoever leaves it gets nothing more."
        options={people.data.people.map(personOption)}
        placeholder={
          people.data.people.length > 0 ? 'Choose a person' : 'Nobody is on the list yet'
        }
        {...form.field('person_id')}
      />
    );
  }
  return (
    <>
      <TextField label="Name of the person" maxLength={200} {...form.field('person_name')} />
      <TextField
        label="Email address"
        hint="When this person leaves the project, delete the rule. The app cannot know it."
        type="email"
        maxLength={254}
        {...form.field('address')}
      />
    </>
  );
}

const personOption = (one: People['people'][number]): Option => ({
  value: one.id,
  label: one.email ? `${one.name} (${one.email})` : one.name,
  ...(one.email ? {} : { blockedReason: 'no email address' }),
});

const hasList = (people: Loadable<People>) => people.status === 'ready' && people.data.has_list;

const isMail = (values: Values, channels: readonly Channel[]) =>
  channels.find((one) => one.id === values.channel_id)?.kind === 'email';

function start(rule: Rule | null, channels: readonly Channel[]): Values {
  const only = channels.length === 1 ? channels[0]?.id : undefined;
  return {
    approval: rule?.about.includes('approval') ?? true,
    failure: rule?.about.includes('failure') ?? true,
    drift: rule?.about.includes('drift') ?? true,
    budget: rule?.about.includes('budget') ?? true,
    channel_id: rule?.channel_id ?? only ?? '',
    project_id: rule ? (rule.project_id ?? EVERY) : EVERY,
    person_id: rule?.person_id ?? '',
    person_name: rule?.person_name ?? '',
    address: rule?.address ?? '',
    timing: rule?.summary_at ? 'daily' : 'now',
    has_quiet: Boolean(rule?.quiet_from),
    quiet_from: rule?.quiet_from ?? '20:00',
    quiet_until: rule?.quiet_until ?? '07:00',
    summary_at: rule?.summary_at ?? '08:00',
    time_zone: rule?.time_zone ?? ownTimeZone(),
    is_on: rule?.is_on ?? true,
  };
}

function check(values: Values, toMail: boolean, fromList: boolean): FormErrors<Values> {
  const errors: FormErrors<Values> = {};
  if (!ABOUTS.some((about) => values[about])) errors.approval = 'Choose at least one of the four.';
  if (!values.channel_id) errors.channel_id = 'Choose a channel.';
  if (toMail && fromList && !values.person_id) errors.person_id = 'Choose a person.';
  if (toMail && !fromList) {
    if (!values.person_name.trim()) errors.person_name = 'Enter a name.';
    if (!looksLikeEmail(values.address.trim())) errors.address = 'Enter one email address.';
  }
  if (values.timing === 'daily') {
    if (!values.summary_at) errors.summary_at = 'Enter a time.';
  } else if (values.has_quiet) {
    if (!values.quiet_from) errors.quiet_from = 'Enter a time.';
    if (!values.quiet_until) errors.quiet_until = 'Enter a time.';
    else if (values.quiet_from === values.quiet_until) errors.quiet_until = 'Enter another time.';
  }
  return errors;
}

function draftOf(values: Values, toMail: boolean): Draft {
  const isQuiet = values.timing === 'now' && values.has_quiet;
  return {
    channel_id: values.channel_id,
    project_id: values.project_id === EVERY ? null : values.project_id,
    person_id: (toMail && values.person_id) || null,
    person_name: toMail ? values.person_name.trim() : '',
    address: toMail ? values.address.trim() : '',
    about: ABOUTS.filter((about) => values[about]),
    time_zone: values.time_zone,
    // Some browsers add seconds.
    quiet_from: isQuiet ? values.quiet_from.slice(0, 5) : null,
    quiet_until: isQuiet ? values.quiet_until.slice(0, 5) : null,
    summary_at: values.timing === 'daily' ? values.summary_at.slice(0, 5) : null,
    is_on: values.is_on,
  };
}
