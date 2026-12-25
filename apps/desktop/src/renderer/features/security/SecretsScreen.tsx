/** Passwords and keys: where they are, and which to enter again (DSK-11). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  Load,
  Notice,
  plural,
  RadioField,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { useMe } from './rights';
import { SecurityFrame } from './SecurityFrame';
import { VaultsCard } from './Vaults';
import { WorkspaceKeyCard } from './WorkspaceKey';
import { SECRET_STATES, type SecretItem } from './words';

type Store = Schemas['SecretStoreView'];

export function SecretsScreen() {
  const [version, setVersion] = useState(0);
  const reload = () => setVersion((old) => old + 1);
  const state = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/secrets', { signal })),
    [version],
  );
  const me = useMe();
  return (
    <SecurityFrame active="/security/secrets" me={me}>
      <p>
        The app keeps passwords and keys in its secret store, and never readable in the workspace, a
        log or a file. They can also stay in a vault of your company. No screen can show one.
      </p>
      <Load state={state} loadingLabel="Asking the secret store">
        {(loaded) => (
          <>
            <StoreState store={loaded.store} onUnlocked={reload} />
            <SecretList {...loaded} onChanged={reload} />
          </>
        )}
      </Load>
      <VaultsCard onChanged={reload} />
      <WorkspaceKeyCard />
    </SecurityFrame>
  );
}

function StoreState({ store, onUnlocked }: { store: Store; onUnlocked: () => void }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  if (store.state === 'ready') {
    return <Notice tone="good" title={`${store.name} is ready.`} />;
  }
  if (store.state === 'unavailable') {
    return (
      <Notice tone="warn" title="There is no safe place to save passwords and keys.">
        {store.reason} {store.next_step}
      </Notice>
    );
  }
  async function unlock() {
    setBusy(true);
    setFailed(null);
    try {
      await unwrap(engine.POST('/api/v1/security/secrets/unlock'));
      onUnlocked();
    } catch (error) {
      setFailed(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Notice
      tone="warn"
      title={`${store.name} is locked.`}
      action={
        <Button busy={busy} onClick={unlock}>
          Unlock the store
        </Button>
      }
    >
      {failed ?? 'Your operating system asks for its password in a window of its own.'}
    </Notice>
  );
}

function SecretList(props: { store: Store; secrets: SecretItem[]; onChanged: () => void }) {
  const { secrets, store } = props;
  const [entering, setEntering] = useState<SecretItem | null>(null);
  const [deleting, setDeleting] = useState<SecretItem | null>(null);
  const missing = secrets.filter((secret) => secret.state === 'needs_entry').length;
  return (
    <>
      {missing > 0 && (
        <Notice
          tone="warn"
          title={`${plural(missing, 'password or key is', 'passwords and keys are')} not on this computer.`}
        >
          This happens after a move to another computer, or when a value was changed outside the
          app. What needs them waits until you enter them again.
        </Notice>
      )}
      <DataTable
        label="Passwords and keys"
        layout="fit"
        rows={secrets}
        rowId={(row) => row.name}
        columns={[
          {
            id: 'label',
            header: 'What it is for',
            cell: (row) => (
              <>
                {row.screen_path ? <Link to={row.screen_path}>{row.label}</Link> : row.label}
                {row.reference && (
                  <>
                    <br />
                    <code>{row.reference}</code>
                  </>
                )}
              </>
            ),
            minWidth: 14,
            grow: 3,
            sortValue: (row) => row.label,
          },
          {
            id: 'state',
            header: 'State',
            cell: (row) => (
              <StatusLabel tone={SECRET_STATES[row.state].tone}>
                {SECRET_STATES[row.state].words}
              </StatusLabel>
            ),
            minWidth: 10,
            sortValue: (row) => SECRET_STATES[row.state].words,
          },
          {
            id: 'updated',
            header: 'Entered',
            cell: (row) => formatDateTime(row.updated_at),
            minWidth: 11,
            sortValue: (row) => row.updated_at,
          },
          {
            id: 'change',
            header: 'Change',
            cell: (row) => (
              <>
                <Button size="small" onClick={() => setEntering(row)}>
                  Enter again
                </Button>{' '}
                <Button size="small" onClick={() => setDeleting(row)}>
                  Delete
                </Button>
              </>
            ),
            minWidth: 14,
          },
        ]}
        whenEmpty={
          <EmptyState title="No passwords or keys yet">
            They appear here when you connect a source or a hosted model.
          </EmptyState>
        }
      />
      <Dialog
        open={entering !== null}
        title={entering?.label ?? ''}
        onClose={() => setEntering(null)}
        size="small"
      >
        {entering && (
          <EnterForm
            secret={entering}
            store={store}
            onCancel={() => setEntering(null)}
            onSaved={() => {
              setEntering(null);
              props.onChanged();
            }}
          />
        )}
      </Dialog>
      <ConfirmDialog
        open={deleting !== null}
        title={`Delete “${deleting?.label ?? ''}”?`}
        confirmLabel="Delete for good"
        danger
        onClose={() => setDeleting(null)}
        onConfirm={async () => {
          if (!deleting) return;
          const query = { name: deleting.name };
          await unwrap(engine.DELETE('/api/v1/security/secrets', { params: { query } }));
          setDeleting(null);
          props.onChanged();
        }}
      >
        {deleting?.reference
          ? 'The app forgets the reference. In the vault nothing changes.'
          : 'It is removed from the secret store.'}{' '}
        What uses it stops working until you enter a new one.
      </ConfirmDialog>
    </>
  );
}

type Keep = 'store' | 'session';

function EnterForm(props: {
  secret: SecretItem;
  store: Store;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const noStore = props.store.state === 'unavailable';
  const form = useForm({
    initial: { value: '', keep: (noStore ? '' : 'store') as Keep | '' },
    validate: (values) => ({
      value: values.value ? null : 'Enter the password or key.',
      keep: values.keep ? null : 'Choose where to keep it.',
    }),
    onSubmit: async (values) => {
      const body = {
        name: props.secret.name,
        value: values.value,
        session_only: values.keep === 'session',
      };
      await unwrap(engine.PUT('/api/v1/security/secrets', { body }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save the new value" onCancel={props.onCancel}>
      <TextField
        label="New password or key"
        hint="Or a reference to one of your vaults, such as vault:claims/crm#password"
        type="password"
        autoComplete="off"
        {...form.field('value')}
      />
      <RadioField<Keep>
        label="Where to keep it"
        options={[
          {
            value: 'store',
            label: props.store.name,
            ...(noStore && { blockedReason: props.store.reason ?? 'There is no safe store.' }),
          },
          {
            value: 'session',
            label: 'For this session only',
            hint: 'It stays in the memory of the app and is gone when the app closes.',
          },
        ]}
        {...form.field('keep')}
      />
    </Form>
  );
}
