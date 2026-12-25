/** Adds a team server: its address, then what it says about itself, then a name. */
import { Form, KeyValueList, Notice, TextField, useForm } from '@nexgile/ui';
import { useState } from 'react';
import type { Problem, ServerFound } from '../../../../preload/contract';
import { servers, resultOf } from './servers';

const INTERNAL = 'desktop.server_internal';

interface Found {
  found: ServerFound;
  internal: boolean;
}

export function AddServer(props: { onAdded: (id: string) => void; onCancel: () => void }) {
  const [answer, setAnswer] = useState<Found | null>(null);
  return answer ? (
    <NameForm {...props} {...answer} onBack={() => setAnswer(null)} />
  ) : (
    <AddressForm onFound={setAnswer} onCancel={props.onCancel} />
  );
}

function AddressForm(props: { onFound: (answer: Found) => void; onCancel: () => void }) {
  const { onFound, onCancel } = props;
  const [asking, setAsking] = useState<Problem | null>(null);
  const look = async (address: string, internal: boolean) => {
    const found = await resultOf(servers()?.look(address, internal));
    onFound({ found, internal });
  };
  const form = useForm({
    initial: { address: '' },
    validate: ({ address }) => ({
      address: address.trim() ? null : 'Enter the address of the server.',
    }),
    onSubmit: async ({ address }) => {
      setAsking(null);
      const answer = await servers()?.look(address.trim(), false);
      if (answer?.problem?.code === INTERNAL) setAsking(answer.problem);
      else if (answer?.problem) throw answer.problem;
      else if (answer) onFound({ found: answer.value, internal: false });
    },
  });
  // The company runs its server in its own network, so this is the usual case. The user says yes all the
  // same: an address that somebody sent them could lead to another machine there.
  const inside = useForm({
    initial: {},
    onSubmit: () => look(form.values.address.trim(), true),
  });
  if (asking) {
    return (
      <Form form={inside} submitLabel="Connect" cancelLabel="Back" onCancel={() => setAsking(null)}>
        <Notice tone="info" title={asking.detail}>
          Connect if you got this address from your company.
        </Notice>
      </Form>
    );
  }
  return (
    <Form form={form} submitLabel="Look for the server" onCancel={onCancel}>
      <TextField
        label="Address of the server"
        hint="You get it from the person who runs the server, for example https://nx.example.com"
        dir="ltr"
        inputMode="url"
        autoComplete="off"
        spellCheck={false}
        {...form.field('address')}
      />
    </Form>
  );
}

function NameForm(props: Found & { onAdded: (id: string) => void; onBack: () => void }) {
  const { found, internal, onAdded, onBack } = props;
  const form = useForm({
    initial: { name: new URL(found.address).hostname },
    validate: ({ name }) => ({ name: name.trim() ? null : 'Enter a name.' }),
    onSubmit: async ({ name }) => {
      const { address } = found;
      onAdded((await resultOf(servers()?.add({ address, name: name.trim(), internal }))).id);
    },
  });
  return (
    <Form form={form} submitLabel="Add and sign in" cancelLabel="Back" onCancel={onBack}>
      <Notice tone="good" title="Found a team server">
        Its certificate is valid, and it works with this version of the app.
      </Notice>
      <KeyValueList
        items={[
          { label: 'Address', value: <span dir="ltr">{found.address}</span> },
          { label: 'Version', value: found.version },
          {
            label: 'Sign-in',
            value: found.signIn === 'key' ? 'One key for everybody' : 'With your own login',
          },
        ]}
      />
      <TextField
        label="Name"
        hint="The app shows it on every screen while you work there."
        maxLength={80}
        autoComplete="off"
        {...form.field('name')}
      />
    </Form>
  );
}
