/** Hugging Face, and private servers that offer models in the same way. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  DataTable,
  Dialog,
  Form,
  StatusLabel,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { TokenDialog } from './TokenForm';
import type { ModelAddress } from './words';

type Question = { ask: 'add' } | { ask: 'token' | 'forget' | 'remove'; address: ModelAddress };

export function AddressesCard(props: { addresses: ModelAddress[]; onChanged: () => void }) {
  const { addresses, onChanged } = props;
  const [question, setQuestion] = useState<Question | null>(null);
  const close = () => setQuestion(null);
  const done = () => {
    close();
    onChanged();
  };
  const address = question && question.ask !== 'add' ? question.address : null;
  // Hugging Face is always on the list, unless the organisation has set another address, or none.
  if (addresses.length === 0)
    return (
      <Card title="Places to load models from">
        <p>
          Your organisation has set that models come from no address. You can take them from a
          folder on this computer.
        </p>
      </Card>
    );
  const isSet = addresses.some((it) => it.set_by_organisation);
  return (
    <Card
      title="Places to load models from"
      actions={
        !isSet && (
          <Button icon="add" onClick={() => setQuestion({ ask: 'add' })}>
            Add a server
          </Button>
        )
      }
    >
      {isSet && <p>Set by your organisation. Models can come from no other address.</p>}
      <DataTable
        label="Places to load models from"
        layout="fit"
        rows={addresses}
        rowId={(row) => row.id}
        columns={[
          {
            id: 'name',
            header: 'Name',
            grow: 2,
            minWidth: 12,
            cell: (row) => (
              <div>
                {row.name}
                <div className="nx-hint">{row.url}</div>
              </div>
            ),
          },
          {
            id: 'allowed',
            header: 'Connection',
            minWidth: 10,
            cell: (row) => (
              <StatusLabel tone={row.is_allowed ? 'good' : 'quiet'}>
                {row.is_allowed ? 'Allowed' : 'Not allowed yet'}
              </StatusLabel>
            ),
          },
          {
            id: 'token',
            header: 'Token',
            minWidth: 8,
            cell: (row) => (row.has_token ? 'Saved' : 'None'),
          },
          {
            id: 'actions',
            header: 'Actions',
            grow: 2,
            minWidth: 18,
            cell: (row) => (
              <div className="nx-row">
                <Button
                  size="small"
                  aria-label={`${row.has_token ? 'Replace' : 'Enter'} token for “${row.name}”`}
                  onClick={() => setQuestion({ ask: 'token', address: row })}
                >
                  {row.has_token ? 'Replace token' : 'Enter token'}
                </Button>
                {row.has_token && (
                  <Button
                    size="small"
                    aria-label={`Delete token for “${row.name}”`}
                    onClick={() => setQuestion({ ask: 'forget', address: row })}
                  >
                    Delete token
                  </Button>
                )}
                {row.can_be_removed && (
                  <Button
                    size="small"
                    aria-label={`Remove “${row.name}”`}
                    onClick={() => setQuestion({ ask: 'remove', address: row })}
                  >
                    Remove
                  </Button>
                )}
              </div>
            ),
          },
        ]}
      />
      {question?.ask === 'add' && <AddServer onClose={close} onSaved={done} />}
      {question?.ask === 'token' && (
        <TokenDialog address={question.address} onClose={close} onSaved={done} />
      )}
      <ConfirmDialog
        open={question?.ask === 'forget'}
        danger
        title={`Delete token for “${address?.name}”?`}
        confirmLabel="Delete the token"
        onClose={close}
        onConfirm={async () => {
          if (!address) return;
          await unwrap(
            engine.PUT('/api/v1/catalogue/addresses/{address_id}/token', {
              params: { path: { address_id: address.id } },
              body: { token: null, session_only: false },
            }),
          );
          onChanged();
        }}
      >
        Models that need it cannot be loaded until you enter one again.
      </ConfirmDialog>
      <ConfirmDialog
        open={question?.ask === 'remove'}
        danger
        title={`Remove “${address?.name}”?`}
        confirmLabel="Remove the server"
        onClose={close}
        onConfirm={async () => {
          if (!address) return;
          await unwrap(
            engine.DELETE('/api/v1/catalogue/addresses/{address_id}', {
              params: { path: { address_id: address.id } },
            }),
          );
          onChanged();
        }}
      >
        The app deletes its token and stops connecting to it. Models that came from there stay.
      </ConfirmDialog>
    </Card>
  );
}

function AddServer({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const form = useForm({
    initial: { name: '', url: '', inside: true },
    validate: ({ name, url }) => ({
      name: name.trim() ? null : 'Enter a name.',
      url: /^https?:\/\/\S+$/.test(url.trim())
        ? null
        : 'Enter an address that begins with https://.',
    }),
    onSubmit: async ({ name, url, inside }) => {
      await unwrap(
        engine.POST('/api/v1/catalogue/addresses', {
          body: { name: name.trim(), url: url.trim(), is_internal: inside },
        }),
      );
      announce(`${name.trim()} was added.`);
      onSaved();
    },
  });
  return (
    <Dialog open title="Add a server with models" onClose={onClose}>
      <p>
        For a server in your company that offers models like Hugging Face does, such as a mirror. If
        it has a certificate of your company, add that under Security, “Outgoing connections”,
        first.
      </p>
      <Form form={form} submitLabel="Allow and add" onCancel={onClose}>
        <TextField label="Name" {...form.field('name')} />
        <TextField
          label="Address"
          hint="The part in front of “/api/models”, for example https://models.example.com/hf."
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
