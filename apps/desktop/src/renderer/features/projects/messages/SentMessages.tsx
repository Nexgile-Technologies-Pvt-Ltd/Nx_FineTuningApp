/** What went out in the last 90 days, and what did not arrive. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  KeyValueList,
  StatusLabel,
  toProblem,
  type Problem,
  Toolbar,
  useCursorRows,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { SENT, type Sent } from './words';

const columns: Array<Column<Sent>> = [
  { id: 'at', header: 'Made', cell: (one) => formatDateTime(one.created_at), minWidth: 11 },
  { id: 'what', header: 'About', cell: (one) => one.summary, minWidth: 14, grow: 3 },
  {
    id: 'to',
    header: 'To',
    cell: (one) => <bdi>{[one.person_name, one.channel_name].filter(Boolean).join(', ')}</bdi>,
    minWidth: 12,
    grow: 2,
  },
  { id: 'state', header: 'State', cell: (one) => <State message={one} />, minWidth: 11 },
];

function State({ message }: { message: Sent }) {
  const { tone, icon, words } = SENT[message.state];
  return (
    <StatusLabel
      tone={message.state === 'waiting' && message.error ? 'warn' : tone}
      {...(icon ? { icon } : {})}
    >
      {words}
    </StatusLabel>
  );
}

export function SentMessages(props: { round: number; onChanged: () => void }) {
  const { round, onChanged } = props;
  const [onlyLost, setOnlyLost] = useState(false);
  const [open, setOpen] = useState<Sent | null>(null);
  const rows = useCursorRows<Sent>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/projects/messages/sent', {
          params: { query: { limit, not_delivered: onlyLost, ...(cursor ? { cursor } : {}) } },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [round, onlyLost],
  );
  return (
    <Card title="Messages">
      <Toolbar label="Filters">
        <CheckboxField
          label="Only those that did not arrive, or perhaps not"
          checked={onlyLost}
          onChange={setOnlyLost}
        />
      </Toolbar>
      <DataTable
        label="Messages"
        columns={columns}
        rows={rows}
        rowId={(one) => one.id}
        onOpenRow={setOpen}
        maxHeight="24rem"
        whenEmpty={
          onlyLost ? (
            <EmptyState title="Every message arrived">
              The app knows of none that a service did not take.
            </EmptyState>
          ) : (
            <EmptyState title="No message yet">
              Here you see what the app sent in the last 90 days.
            </EmptyState>
          )
        }
      />
      {open && <OneMessage message={open} onSent={onChanged} onClose={() => setOpen(null)} />}
    </Card>
  );
}

function OneMessage(props: { message: Sent; onSent: () => void; onClose: () => void }) {
  const { message, onSent, onClose } = props;
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const canSend = message.state === 'failed' || message.state === 'unclear';

  async function sendAgain() {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/projects/messages/sent/{message_id}/again', {
          params: { path: { message_id: message.id } },
        }),
      );
      onSent();
      onClose();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      title={message.summary}
      onClose={onClose}
      footer={
        <>
          {canSend && (
            <Button variant="primary" busy={busy} onClick={() => void sendAgain()}>
              Send again
            </Button>
          )}
          <Button onClick={onClose}>Close</Button>
        </>
      }
    >
      <div className="nx-stack">
        <KeyValueList
          items={[
            { label: 'State', value: <State message={message} /> },
            { label: 'Channel', value: message.channel_name },
            ...(message.address
              ? [{ label: 'To', value: `${message.person_name}, ${message.address}` }]
              : []),
            { label: 'Events in it', value: message.item_count },
            { label: 'Made', value: formatDateTime(message.created_at) },
            ...(message.ended_at
              ? [{ label: 'Ended', value: formatDateTime(message.ended_at) }]
              : []),
          ]}
        />
        {message.error && (
          <p>
            {message.error} {message.next_step}
          </p>
        )}
        {message.state === 'unclear' && (
          <p>The app does not send it again by itself, so that nobody gets it twice.</p>
        )}
        {problem && <ErrorState problem={problem} compact />}
      </div>
    </Dialog>
  );
}
