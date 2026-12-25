/** The state of the connection, and every step that needs one. */
import { Button, type Column, DataTable, Load, Notice, SidePanel } from '@nexgile/ui';
import { useState } from 'react';
import { PURPOSES, STEPS } from './steps';
import {
  type State,
  stateOf,
  type Trouble,
  troubles,
  useConnectionDetails,
  useHasNetwork,
} from './useConnection';

const WORDS: Record<State, { label: string; title: string; text: string }> = {
  online: {
    label: 'Online',
    title: 'This computer has a network.',
    text: 'The app connects only for the steps below, and only to addresses that were allowed.',
  },
  offline: {
    label: 'Offline',
    title: 'This computer has no network.',
    text: 'Everything on this computer works. Only the steps below have to wait.',
  },
  chosen: {
    label: 'Working offline',
    title: 'The app is set to work offline.',
    text: 'It connects to nobody. You can change this in Security, under “Outgoing connections”.',
  },
};

export function ConnectionButton({ hasSecurity }: { hasSecurity: boolean }) {
  const hasNetwork = useHasNetwork();
  const details = useConnectionDetails(hasSecurity);
  const [open, setOpen] = useState(false);
  const { chosenOffline = false, last = [] } = details.status === 'ready' ? details.data : {};
  const state = stateOf(hasNetwork, chosenOffline);
  const words = WORDS[state];
  return (
    <>
      <Button
        icon={state === 'online' ? 'stateGood' : 'stateOff'}
        aria-haspopup="dialog"
        onClick={() => {
          details.reload();
          setOpen(true);
        }}
      >
        {words.label}
      </Button>
      <SidePanel open={open} title="Connection" onClose={() => setOpen(false)}>
        <div className="nx-stack">
          <Notice tone={state === 'online' ? 'good' : 'warn'} title={words.title}>
            {words.text}
          </Notice>
          <Load state={details} loadingLabel="Reading the last connections">
            {() => <Troubles found={troubles(state, last)} />}
          </Load>
          <h3>Steps that need a connection</h3>
          <DataTable
            label="Steps that need a connection"
            layout="fit"
            columns={COLUMNS}
            rows={PURPOSES}
            rowId={(purpose) => purpose}
          />
        </div>
      </SidePanel>
    </>
  );
}

const COLUMNS: Column<(typeof PURPOSES)[number]>[] = [
  { id: 'step', header: 'Step', minWidth: 11, cell: (purpose) => STEPS[purpose].step },
  { id: 'why', header: 'Why', minWidth: 10, cell: (purpose) => STEPS[purpose].why },
  {
    id: 'offline',
    header: 'Works offline',
    minWidth: 10,
    cell: (purpose) => STEPS[purpose].offline,
  },
];

function Troubles({ found }: { found: readonly Trouble[] }) {
  const blocked = found.filter((one) => one.kind === 'blocked').map((one) => one.host);
  const refused = found.filter((one) => one.kind === 'refused').map((one) => one.host);
  return (
    <>
      {blocked.length > 0 && (
        <Notice tone="warn" title="Blocked or not answering">
          The computer has a network, but these addresses did not answer the last time:{' '}
          <span dir="ltr">{[...new Set(blocked)].join(', ')}</span>. The firewall or proxy of your
          company may block them. Show this list to your IT department.
        </Notice>
      )}
      {refused.length > 0 && (
        <Notice tone="info" title="Not allowed in this app">
          The app did not connect to <span dir="ltr">{[...new Set(refused)].join(', ')}</span>,
          because nobody has allowed it. You can allow an address in Security, under “Outgoing
          connections”.
        </Notice>
      )}
    </>
  );
}
