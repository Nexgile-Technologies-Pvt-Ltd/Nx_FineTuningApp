/** Add a service that takes messages, or change it. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  ConfirmDialog,
  Form,
  type FormErrors,
  type FormState,
  NumberField,
  parseNumber,
  RadioField,
  TextField,
  toProblem,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { type Channel, type ChannelKind, looksLikeEmail, placeOf } from './words';

type Draft = Schemas['MessageChannelDraft'];
type Made = Schemas['NewMessageChannel'];
type MailSecurity = NonNullable<Channel['security']>;

const KINDS: Array<{ value: ChannelKind; label: string; hint: string }> = [
  { value: 'email', label: 'Email', hint: 'Through your own mail server.' },
  { value: 'slack', label: 'Slack', hint: 'To one channel of your Slack workspace.' },
  { value: 'teams', label: 'Teams', hint: 'To one channel or chat of Microsoft Teams.' },
  { value: 'webhook', label: 'Your own program', hint: 'Any program that takes a webhook.' },
];

const WHERE: Record<Exclude<ChannelKind, 'email'>, string> = {
  slack:
    'In Slack, make an app with “Incoming Webhooks” and add a webhook for your channel. It begins with https://hooks.slack.com/.',
  teams:
    'In Teams, open “Workflows” for the channel and choose the one that posts when a webhook request is received. It shows the address at the end.',
  webhook: 'The address where your program takes messages. It begins with https://.',
};

interface Values {
  kind: ChannelKind;
  name: string;
  host: string;
  port: string;
  security: MailSecurity;
  sender: string;
  user: string;
  password: string;
  url: string;
  is_on: boolean;
  session_only: boolean;
}

const NOT_ALLOWED = 'projects.message_address_not_allowed';
const INSIDE = 'projects.message_address_inside';
const NO_STORE = 'security.secret_store_unavailable';

interface Question {
  place: string;
  isInside: boolean;
  values: Values;
}

export function ChannelForm(props: {
  channel: Channel | null;
  onSaved: (made: Made) => void;
  onCancel: () => void;
}) {
  const { channel, onSaved, onCancel } = props;
  const [question, setQuestion] = useState<Question | null>(null);
  const form = useForm<Values>({
    initial: {
      kind: channel?.kind ?? 'email',
      name: channel?.name ?? '',
      host: channel?.kind === 'email' ? channel.host : '',
      port: String(channel?.kind === 'email' ? channel.port : 587),
      security: channel?.security ?? 'starttls',
      sender: channel?.sender ?? '',
      user: channel?.user ?? '',
      password: '',
      url: '',
      is_on: channel?.is_on ?? true,
      session_only: false,
    },
    validate: (values) => check(values, channel),
    onSubmit: (values) => save(values, null),
  });
  const { kind } = form.values;

  async function save(values: Values, yes: Question | null) {
    const body = draftOf(values);
    if (yes) Object.assign(body, { allow: yes.place, allow_internal: yes.isInside });
    try {
      onSaved(await send(channel, body));
    } catch (error) {
      const { code } = toProblem(error);
      const isInside = code === INSIDE;
      const isNew = isInside !== yes?.isInside;
      if ((isInside || code === NOT_ALLOWED) && isNew) {
        setQuestion({ place: placeFor(values, channel), isInside, values });
        // The second question takes the place of the first one, and the form keeps what was typed.
        if (yes) return;
      }
      throw error;
    }
  }

  return (
    <>
      <Form form={form} submitLabel={channel ? 'Save' : 'Add the channel'} onCancel={onCancel}>
        {!channel && (
          <RadioField<ChannelKind> label="Service" options={KINDS} {...form.field('kind')} />
        )}
        <TextField
          label="Name"
          hint="So that you find it again, such as “Slack of the claims team”."
          maxLength={100}
          {...form.field('name')}
        />
        {kind === 'email' ? (
          <MailFields form={form} hasPassword={Boolean(channel?.user)} />
        ) : (
          <TextField
            label="Address of the webhook"
            hint={
              channel
                ? 'Leave it empty to keep the saved one. The app never shows it again, because whoever knows it can write there.'
                : WHERE[kind]
            }
            autoComplete="off"
            spellCheck={false}
            maxLength={4000}
            optional={channel !== null}
            {...form.field('url')}
          />
        )}
        {channel && (
          <CheckboxField
            label="Send messages through this channel"
            hint="While it is off, nothing goes out here, and nothing is sent later."
            {...form.check('is_on')}
          />
        )}
        {(form.problem?.code === NO_STORE || form.values.session_only) && (
          <CheckboxField
            label="Keep the password or address only until the app closes"
            hint="This computer has no safe place for it. After the next start you enter it again."
            {...form.check('session_only')}
          />
        )}
      </Form>
      {question && (
        <ConfirmDialog
          key={String(question.isInside)}
          open
          title={`Send messages to ${question.place}?`}
          confirmLabel={question.isInside ? 'Allow this computer' : 'Allow and save'}
          onConfirm={() => save(question.values, question)}
          onClose={() => setQuestion((now) => (now === question ? null : now))}
        >
          {question.isInside ? (
            <p>
              This is a computer inside your network. Messages of the app would reach a service that
              only your network can see. Allow it only if you know what runs there.
            </p>
          ) : (
            <p>
              The app connects only to addresses that somebody has allowed. The messages name the
              project, the model line and what happened, never the text of a document. Check that
              the address is right.
            </p>
          )}
        </ConfirmDialog>
      )}
    </>
  );
}

function MailFields(props: { form: FormState<Values>; hasPassword: boolean }) {
  const { form, hasPassword } = props;
  return (
    <>
      <TextField
        label="Mail server"
        hint="The name of the server that sends mail, such as smtp.example.com."
        autoComplete="off"
        spellCheck={false}
        maxLength={253}
        {...form.field('host')}
      />
      <RadioField<MailSecurity>
        label="Encryption"
        options={[
          { value: 'starttls', label: 'STARTTLS', hint: 'Mostly on port 587.' },
          { value: 'tls', label: 'TLS from the start', hint: 'Mostly on port 465.' },
        ]}
        {...form.field('security')}
        onChange={(security) => {
          const usual = { starttls: '587', tls: '465' } as const;
          if (Object.values<string>(usual).includes(form.values.port)) {
            form.set('port', usual[security]);
          }
          form.set('security', security);
        }}
      />
      <NumberField label="Port" {...form.field('port')} />
      <TextField
        label="Sender"
        hint="The address that the mails come from."
        type="email"
        maxLength={254}
        {...form.field('sender')}
      />
      <TextField
        label="User name"
        hint="Leave it empty if the server needs no sign-in."
        autoComplete="off"
        optional
        maxLength={254}
        {...form.field('user')}
      />
      <TextField
        label="Password"
        hint={
          hasPassword
            ? 'Leave it empty to keep the saved one.'
            : 'Some services need a password that is made for one app.'
        }
        type="password"
        autoComplete="new-password"
        optional
        maxLength={4000}
        {...form.field('password')}
      />
    </>
  );
}

function check(values: Values, channel: Channel | null): FormErrors<Values> {
  const errors: FormErrors<Values> = {};
  if (!values.name.trim()) errors.name = 'Enter a name.';
  if (values.kind !== 'email') {
    if (values.url.trim() ? !placeOf(values.url) : !channel) {
      errors.url = 'Enter the whole address. It begins with https://.';
    }
    return errors;
  }
  const port = parseNumber(values.port);
  if (!values.host.trim()) errors.host = 'Enter the name of the mail server.';
  else if (/[/\s@]/.test(values.host.trim()))
    errors.host = 'Only the name, without https:// or a path.';
  if (port === null || !Number.isInteger(port) || port < 1 || port > 65535) {
    errors.port = 'Enter a number from 1 to 65535.';
  }
  if (!looksLikeEmail(values.sender.trim())) errors.sender = 'Enter one email address.';
  if (values.user.trim() && !values.password && !channel?.user) {
    errors.password = 'Enter the password of this user.';
  }
  return errors;
}

function draftOf(values: Values): Draft {
  const isMail = values.kind === 'email';
  return {
    kind: values.kind,
    name: values.name,
    is_on: values.is_on,
    host: isMail ? values.host.trim() : '',
    port: isMail ? Number(parseNumber(values.port)) : 587,
    security: values.security,
    sender: isMail ? values.sender.trim() : '',
    user: isMail ? values.user.trim() : '',
    password: isMail ? values.password : '',
    url: isMail ? '' : values.url.trim(),
    allow: '',
    allow_internal: false,
    session_only: values.session_only,
  };
}

function placeFor(values: Values, channel: Channel | null): string {
  if (values.kind === 'email') {
    return `${values.host.trim().toLowerCase()}:${Number(parseNumber(values.port))}`;
  }
  return placeOf(values.url) || `${channel?.host}:${channel?.port}`;
}

async function send(channel: Channel | null, body: Draft): Promise<Made> {
  if (!channel) return unwrap(engine.POST('/api/v1/projects/messages/channels', { body }));
  const saved = await unwrap(
    engine.PUT('/api/v1/projects/messages/channels/{channel_id}', {
      params: { path: { channel_id: channel.id } },
      body,
    }),
  );
  return { channel: saved, signing_key: null };
}
