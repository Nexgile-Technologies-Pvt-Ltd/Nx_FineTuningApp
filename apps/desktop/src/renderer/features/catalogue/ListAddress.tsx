/** Where the app looks for a newer list once a day. Without an address it never connects. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  CheckboxField,
  ConfirmDialog,
  Dialog,
  ErrorState,
  Form,
  formatDateTime,
  Notice,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { useAction } from './useAction';
import type { TakenList, Updates } from './words';

export function ListAddress(props: {
  address: Updates['address'];
  onTaken: (result: TakenList) => void;
  onChanged: () => void;
}) {
  const { address, onTaken, onChanged } = props;
  const [asking, setAsking] = useState<'address' | 'remove' | null>(null);
  const close = () => setAsking(null);
  const look = useAction(async () => {
    try {
      onTaken(await unwrap(engine.POST('/api/v1/catalogue/updates/look')));
    } catch (error) {
      onChanged();
      throw error;
    }
  });
  return (
    <div className="nx-stack">
      {address ? (
        <>
          <p>
            The app looks once a day at <span dir="ltr">{address.url}</span>.{' '}
            {address.looked_at
              ? `The last look was on ${formatDateTime(address.looked_at)}.`
              : 'It has not looked there yet.'}
          </p>
          {address.problem && !look.problem && (
            <Notice tone="warn" title="The last look brought nothing">
              {address.problem} The app goes on with the list that it has.
            </Notice>
          )}
        </>
      ) : (
        <p>
          The app does not look for newer lists by itself, because no address is saved. A new
          version of the app brings a new list too.
        </p>
      )}
      {look.problem && <ErrorState problem={look.problem} compact />}
      <div className="nx-row">
        {address && (
          <Button icon="refresh" busy={look.busy} onClick={() => look.run(undefined)}>
            Look now
          </Button>
        )}
        <Button onClick={() => setAsking('address')}>
          {address ? 'Change the address' : 'Look for newer lists by itself'}
        </Button>
        {address && <Button onClick={() => setAsking('remove')}>Stop looking</Button>}
      </div>
      {asking === 'address' && (
        <AddressForm
          url={address?.url ?? ''}
          onClose={close}
          onSaved={() => {
            close();
            onChanged();
          }}
        />
      )}
      <ConfirmDialog
        open={asking === 'remove'}
        title="Stop looking for newer lists?"
        confirmLabel="Stop looking"
        onClose={close}
        onConfirm={async () => {
          await unwrap(engine.DELETE('/api/v1/catalogue/updates/address'));
          onChanged();
        }}
      >
        The app forgets the address and does not connect to it again. The list in use stays.
      </ConfirmDialog>
    </div>
  );
}

function AddressForm(props: { url: string; onClose: () => void; onSaved: () => void }) {
  const form = useForm({
    initial: { url: props.url, inside: false },
    validate: ({ url }) => ({
      url: /^https?:\/\/\S+$/.test(url.trim())
        ? null
        : 'Enter an address that begins with https://.',
    }),
    onSubmit: async ({ url, inside }) => {
      await unwrap(
        engine.PUT('/api/v1/catalogue/updates/address', {
          body: { url: url.trim(), internal: inside },
        }),
      );
      announce('The address was saved.');
      props.onSaved();
    },
  });
  return (
    <Dialog open title="Look for newer lists by itself" onClose={props.onClose}>
      <p>
        Once a day the app then asks this address for a newer list. It sends nothing about you or
        your models. A list counts only with our signature.
      </p>
      <Form form={form} submitLabel="Allow and save" onCancel={props.onClose}>
        <TextField
          label="Address of the list"
          hint="Ask whoever gave you the app for it, or use a copy on a server in your company."
          dir="ltr"
          autoComplete="off"
          {...form.field('url')}
        />
        <CheckboxField
          label="It is inside our own network"
          hint="Without this, the app refuses an address that leads to a computer in your network."
          {...form.check('inside')}
        />
      </Form>
    </Dialog>
  );
}
