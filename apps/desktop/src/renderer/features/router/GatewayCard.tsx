/** Whether the gateway answers, where, and how much time it adds (SRV-1, NFR-6). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  Dialog,
  Form,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  parseNumber,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { useEvery } from './RouterFrame';
import { GATEWAY_STATES, type Gateway, milliseconds } from './words';

/** The limit of NFR-6 (proposed). */
const MOST_ADDED_MS = 100;

export function GatewayCard({ onChanged }: { onChanged: () => void }) {
  const [changing, setChanging] = useState(false);
  const status = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/gateway', { signal })),
    [],
  );
  useEvery(3, status.status === 'ready' ? status.reload : null);
  return (
    <Card
      title="Gateway"
      actions={
        <Button blockedReason={null} onClick={() => setChanging(true)}>
          Change port and access
        </Button>
      }
    >
      <Load state={status} loadingLabel="Asking the gateway">
        {(gateway) => (
          <>
            <Details gateway={gateway} />
            <Dialog
              open={changing}
              title="Change port and access"
              onClose={() => setChanging(false)}
            >
              <AccessForm
                gateway={gateway}
                onCancel={() => setChanging(false)}
                onSaved={() => {
                  setChanging(false);
                  if (status.status === 'ready') status.reload();
                  onChanged();
                }}
              />
            </Dialog>
          </>
        )}
      </Load>
    </Card>
  );
}

function Details({ gateway }: { gateway: Gateway }) {
  const state = GATEWAY_STATES[gateway.state];
  const slow = (gateway.added_ms_p95 ?? 0) >= MOST_ADDED_MS;
  return (
    <div className="nx-stack">
      {gateway.next_step && (
        <Notice tone={gateway.state === 'running' ? 'warn' : state.tone} title={gateway.reason}>
          {gateway.next_step}
        </Notice>
      )}
      {gateway.paused_models.length > 0 && (
        <Notice
          tone="warn"
          title={
            gateway.paused_models.length === 1
              ? 'One model is paused'
              : `${formatNumber(gateway.paused_models.length)} models are paused`
          }
        >
          After several errors in a row, other models get the requests. The list of models says why.
        </Notice>
      )}
      {(gateway.lost_entries ?? 0) > 0 && (
        <Notice
          tone="bad"
          title={`${formatNumber(gateway.lost_entries)} entries of the decision log are lost`}
        >
          The engine could not store them in time. Free some disk space, then restart the app.
        </Notice>
      )}
      <KeyValueList
        items={[
          { label: 'State', value: <StatusLabel tone={state.tone}>{state.words}</StatusLabel> },
          { label: 'Address', value: <code>{gateway.address}</code> },
          {
            label: 'Who can reach it',
            value: gateway.network_access
              ? 'Every computer in your network'
              : 'Only programs on this computer',
          },
          {
            label: 'Time it adds, without the model',
            value: (
              <>
                {milliseconds(gateway.added_ms_p95)}
                {gateway.added_ms_p95 !== null && gateway.added_ms_p95 !== undefined && (
                  <>
                    {' '}
                    for 95 of 100 requests, {milliseconds(gateway.added_ms_p50)} for half of them.
                    Measured on the last {formatNumber(gateway.measured_requests)} answers.{' '}
                    <StatusLabel tone={slow ? 'warn' : 'good'}>
                      {slow ? 'Above' : 'Below'} the limit of {MOST_ADDED_MS} ms
                    </StatusLabel>
                  </>
                )}
              </>
            ),
          },
          ...((gateway.waiting_entries ?? 0) > 0
            ? [
                {
                  label: 'Entries not stored yet',
                  value: formatNumber(gateway.waiting_entries),
                },
              ]
            : []),
        ]}
      />
    </div>
  );
}

function AccessForm(props: { gateway: Gateway; onSaved: () => void; onCancel: () => void }) {
  const port = props.gateway.address.split(':').at(-1) ?? '';
  const form = useForm({
    initial: { port, network: props.gateway.network_access ?? false },
    validate: (values) => {
      const wanted = parseNumber(values.port);
      const right = wanted !== null && Number.isInteger(wanted) && wanted >= 1024;
      return { port: right && wanted <= 65535 ? null : 'Enter a number from 1024 to 65535.' };
    },
    onSubmit: async (values) => {
      const body = { port: parseNumber(values.port) ?? 0, network_access: values.network };
      await unwrap(engine.PUT('/api/v1/router/gateway', { body }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save" onCancel={props.onCancel}>
      {form.values.port !== port && (
        <Notice tone="warn" title="Every agent has the old address stored">
          After this change, enter the new address in each of your agents.
        </Notice>
      )}
      <TextField
        label="Port"
        inputMode="numeric"
        hint="Change it only when another program needs this port."
        {...form.field('port')}
      />
      <CheckboxField
        label="Let other computers in the network call the agents"
        hint="They still need a key. The connection is not encrypted, so use it only in a network that you trust."
        {...form.check('network')}
      />
    </Form>
  );
}
