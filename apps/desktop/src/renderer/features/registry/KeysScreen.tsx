/** The keys that versions are signed with (REG-8). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  Load,
  Notice,
  PageHeader,
  StatusLabel,
  TextAreaField,
  TextField,
  type Tone,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { ReasonDialog } from './ReasonDialog';

type Key = Schemas['KeyView'];

const STATES: Record<Key['state'], { words: string; tone: Tone }> = {
  active: { words: 'In use', tone: 'good' },
  old: { words: 'Earlier key', tone: 'quiet' },
  unknown: { words: 'Not confirmed', tone: 'warn' },
  trusted: { words: 'Trusted', tone: 'good' },
  refused: { words: 'Not trusted', tone: 'bad' },
};

type Open = { action: 'create' } | { action: 'trust' | 'refuse'; key: Key } | null;

export function KeysScreen() {
  const [open, setOpen] = useState<Open>(null);
  const [version, setVersion] = useState(0);
  const keys = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/registry/keys', { signal })),
    [version],
  );
  const close = () => setOpen(null);
  function done() {
    close();
    setVersion((old) => old + 1);
  }

  async function decide(key: Key, trust: boolean, reason: string, label?: string) {
    await unwrap(
      engine.POST('/api/v1/registry/keys/{key_id}/decision', {
        params: { path: { key_id: key.id } },
        body: { trust, reason, ...(label ? { label } : {}) },
      }),
    );
    done();
  }

  const columns: ReadonlyArray<Column<Key>> = [
    { id: 'label', header: 'Name', cell: (row) => row.label, minWidth: 12 },
    { id: 'key', header: 'Key', cell: (row) => <code>{row.fingerprint}</code>, minWidth: 18 },
    {
      id: 'state',
      header: 'State',
      cell: (row) => (
        <StatusLabel tone={STATES[row.state].tone}>{STATES[row.state].words}</StatusLabel>
      ),
    },
    { id: 'made', header: 'Since', cell: (row) => formatDateTime(row.created_at) },
    {
      id: 'actions',
      header: 'Actions',
      cell: (row) =>
        !row.is_own && (
          <>
            {row.state !== 'trusted' && (
              <Button size="small" onClick={() => setOpen({ action: 'trust', key: row })}>
                Confirm key
              </Button>
            )}
            {row.state !== 'refused' && (
              <Button size="small" onClick={() => setOpen({ action: 'refuse', key: row })}>
                Do not trust key
              </Button>
            )}
          </>
        ),
      minWidth: 16,
    },
  ];

  return (
    <div className="nx-stack">
      <PageHeader
        title="Signing keys"
        trail={<Link to="/registry">Model versions</Link>}
        actions={<Button onClick={() => setOpen({ action: 'create' })}>Make a new key</Button>}
      >
        Each version is signed with the key of this workspace, and checked before it is loaded.
      </PageHeader>
      <Load state={keys} loadingLabel="Loading the keys">
        {(rows) => (
          <>
            {rows.some((key) => key.state === 'active' && !key.on_this_computer) && (
              <Notice tone="warn" title="The signing key is not on this computer">
                Versions that are signed already can still be checked. To sign new ones, make a new
                key.
              </Notice>
            )}
            <DataTable
              label="Signing keys"
              layout="fit"
              columns={columns}
              rows={rows}
              rowId={(row) => row.id}
              whenEmpty={
                <EmptyState title="No signing key yet">
                  The app makes one when the first version is registered.
                </EmptyState>
              }
            />
          </>
        )}
      </Load>
      {open?.action === 'create' && <NewKey onDone={done} onClose={close} />}
      {open?.action === 'trust' && (
        <TrustKey
          of={open.key}
          onSubmit={(label, reason) => decide(open.key, true, reason, label)}
          onClose={close}
        />
      )}
      {open?.action === 'refuse' && (
        <ReasonDialog
          title="Do not trust this key"
          submitLabel="Do not trust key"
          onSubmit={(reason) => decide(open.key, false, reason)}
          onClose={close}
        >
          <p>
            Every version that was signed with <code>{open.key.fingerprint}</code> stops loading at
            once.
          </p>
        </ReasonDialog>
      )}
    </div>
  );
}

function NewKey(props: { onDone: () => void; onClose: () => void }) {
  const form = useForm({
    initial: { reason: '', sessionOnly: false },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/registry/keys', {
          body: { reason: values.reason.trim(), session_only: values.sessionOnly },
        }),
      );
      props.onDone();
    },
  });
  return (
    <Dialog open title="Make a new signing key" onClose={props.onClose}>
      <Form form={form} submitLabel="Make key" onCancel={props.onClose}>
        <p>
          New versions are signed with the new key. The present key stays in the list, so that what
          it signed can still be checked.
        </p>
        <TextAreaField label="Reason" maxLength={2000} {...form.field('reason')} />
        <CheckboxField
          label="Keep the key only until the app closes"
          hint="Only for a computer without a secret store. After a restart you need a new key."
          {...form.check('sessionOnly')}
        />
      </Form>
    </Dialog>
  );
}

function TrustKey(props: {
  of: Key;
  onSubmit: (label: string, reason: string) => Promise<void>;
  onClose: () => void;
}) {
  const form = useForm({
    initial: { label: '', reason: '' },
    validate: (values) => ({
      label: values.label.trim() ? null : 'Write whose key this is.',
      reason: values.reason.trim() ? null : 'Write how you checked the key.',
    }),
    onSubmit: (values) => props.onSubmit(values.label.trim(), values.reason.trim()),
  });
  return (
    <Dialog open title="Confirm this key" onClose={props.onClose}>
      <Form form={form} submitLabel="Confirm key" onCancel={props.onClose}>
        <p>Ask the owner to read their key to you, for example on the phone. It must be exactly:</p>
        <p>
          <code>{props.of.fingerprint}</code>
        </p>
        <p>Every version with a valid signature of this key can then be loaded.</p>
        <TextField label="Whose key is it?" maxLength={200} {...form.field('label')} />
        <TextAreaField label="How did you check it?" maxLength={2000} {...form.field('reason')} />
      </Form>
    </Dialog>
  );
}
