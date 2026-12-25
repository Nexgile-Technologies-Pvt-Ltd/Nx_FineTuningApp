/** The services that take messages, and how each one does. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  ConfirmDialog,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  Notice,
  StatusLabel,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { useAction } from '../guide/use-guide';
import { ChannelForm } from './ChannelForm';
import { type Channel, channelState, KIND, looksLikeEmail } from './words';

type Made = Schemas['NewMessageChannel'];
type Open = { what: 'form' | 'delete' | 'test'; channel: Channel | null };

export function Channels(props: { channels: Channel[]; onChanged: () => void }) {
  const { channels, onChanged } = props;
  const [open, setOpen] = useState<Open | null>(null);
  const [made, setMade] = useState<Made | null>(null);
  const [tested, setTested] = useState<string | null>(null);
  const test = useAction();
  const close = () => setOpen(null);
  const add = (
    <Button
      variant={channels.length === 0 ? 'primary' : 'secondary'}
      icon="add"
      onClick={() => setOpen({ what: 'form', channel: null })}
    >
      Add a channel
    </Button>
  );

  async function tryOut(channel: Channel, address: string) {
    setTested(null);
    await unwrap(
      engine.POST('/api/v1/projects/messages/channels/{channel_id}/test', {
        params: { path: { channel_id: channel.id } },
        body: { address },
      }),
    ).finally(onChanged);
    setTested(channel.name);
  }

  return (
    <Card title="Channels" actions={channels.length > 0 && add}>
      {tested && (
        <Notice tone="good" title={`“${tested}” took the test message.`}>
          Look whether it arrived in the right place.
        </Notice>
      )}
      {test.problem && (
        <Notice tone="bad" title="The test message was not sent">
          {test.problem}
        </Notice>
      )}
      {channels.length === 0 ? (
        <EmptyState title="No channel yet" action={add}>
          A channel is the place where messages go: your mail server, a channel in Slack or Teams,
          or a program of your own. Without one, the app sends nothing.
        </EmptyState>
      ) : (
        <ul className="projects-channels" aria-label="Channels">
          {channels.map((channel) => (
            <li key={channel.id}>
              <OneChannel channel={channel} />
              <div className="nx-form-buttons">
                <Button
                  busy={test.busy === channel.id}
                  onClick={() => {
                    if (channel.kind === 'email') setOpen({ what: 'test', channel });
                    else test.run(channel.id, () => tryOut(channel, ''));
                  }}
                  aria-label={`Send a test message through ${channel.name}`}
                >
                  Send a test message
                </Button>
                <Button
                  icon="edit"
                  onClick={() => setOpen({ what: 'form', channel })}
                  aria-label={`Change ${channel.name}`}
                >
                  Change
                </Button>
                <Button
                  variant="quiet"
                  icon="trash"
                  onClick={() => setOpen({ what: 'delete', channel })}
                  aria-label={`Delete ${channel.name}`}
                >
                  Delete
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
      <Dialog
        open={open?.what === 'form'}
        title={open?.channel ? `Change “${open.channel.name}”` : 'Add a channel'}
        onClose={close}
      >
        <ChannelForm
          channel={open?.channel ?? null}
          onSaved={(saved) => {
            close();
            onChanged();
            if (saved.signing_key) setMade(saved);
          }}
          onCancel={close}
        />
      </Dialog>
      {open?.what === 'test' && open.channel && (
        <MailTest channel={open.channel} onSend={tryOut} onClose={close} />
      )}
      {open?.what === 'delete' && open.channel && (
        <DeleteChannel channel={open.channel} onDeleted={onChanged} onClose={close} />
      )}
      {made?.signing_key && (
        <SigningKey
          name={made.channel.name}
          value={made.signing_key}
          onClose={() => setMade(null)}
        />
      )}
    </Card>
  );
}

function OneChannel({ channel }: { channel: Channel }) {
  const state = channelState(channel);
  const { error, next_step, failing_since, next_try_at, last_sent_at } = channel;
  return (
    <div className="projects-channel">
      <h3 dir="auto">{channel.name}</h3>
      <p>
        <StatusLabel tone={state.tone} {...(state.icon ? { icon: state.icon } : {})}>
          {state.words}
        </StatusLabel>
      </p>
      <p className="nx-hint">
        {KIND[channel.kind]}, {channel.host}
        {channel.port !== 443 && `:${channel.port}`}
        {channel.sender && `, from ${channel.sender}`}.{' '}
        {last_sent_at && `Last message: ${formatDateTime(last_sent_at)}.`}
      </p>
      {channel.is_on && failing_since && error && (
        <Notice tone={channel.is_stopped ? 'bad' : 'warn'} title={error}>
          <p>{next_step}</p>
          <p>
            Since {formatDateTime(failing_since)}.{' '}
            {channel.is_stopped
              ? 'The app does not try again until you change or test the channel. What waits is not lost.'
              : next_try_at && `The next try is at ${formatDateTime(next_try_at)}.`}
          </p>
        </Notice>
      )}
    </div>
  );
}

function MailTest(props: {
  channel: Channel;
  onSend: (channel: Channel, address: string) => Promise<void>;
  onClose: () => void;
}) {
  const { channel, onSend, onClose } = props;
  const form = useForm({
    initial: { address: '' },
    validate: ({ address }) => ({
      address: looksLikeEmail(address.trim()) ? null : 'Enter one email address.',
    }),
    onSubmit: async ({ address }) => {
      await onSend(channel, address.trim());
      onClose();
    },
  });
  return (
    <Dialog open size="small" title={`Test “${channel.name}”`} onClose={onClose}>
      <Form form={form} submitLabel="Send a test message" onCancel={onClose}>
        <TextField
          label="Send it to"
          hint="For example to yourself. The address is not saved."
          type="email"
          maxLength={254}
          {...form.field('address')}
        />
      </Form>
    </Dialog>
  );
}

function DeleteChannel(props: { channel: Channel; onDeleted: () => void; onClose: () => void }) {
  const { channel, onDeleted, onClose } = props;
  return (
    <ConfirmDialog
      open
      danger
      title={`Delete “${channel.name}”?`}
      confirmLabel="Delete the channel"
      onConfirm={async () => {
        await unwrap(
          engine.DELETE('/api/v1/projects/messages/channels/{channel_id}', {
            params: { path: { channel_id: channel.id } },
          }),
        );
        onDeleted();
      }}
      onClose={onClose}
    >
      <p>
        Its rules go with it, and so do its messages and what still waits. The service itself stays
        as it is.
      </p>
    </ConfirmDialog>
  );
}

function SigningKey(props: { name: string; value: string; onClose: () => void }) {
  return (
    <Dialog
      open
      title="Save the signing key now"
      onClose={props.onClose}
      footer={
        <Button variant="primary" onClick={props.onClose}>
          I have saved it
        </Button>
      }
    >
      <div className="nx-stack">
        <p>
          With this key your program can check that a message really comes from “{props.name}” of
          this app. The app does not show it again. If it is lost, delete the channel and add it
          again.
        </p>
        <CodeView label="Signing key" text={props.value} />
        <p className="nx-hint">
          Each message is signed as the open standard “Standard Webhooks” describes it. There are
          libraries for most programming languages.
        </p>
      </div>
    </Dialog>
  );
}
