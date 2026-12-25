/** The key of a team server (ADM-5), where its data may be (NFR-12), and whether every connection is encrypted. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  type Problem,
  StatusLabel,
  type Tone,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { engine } from '../../app/engine';
import { PlacesCard, RegionsCard } from './Regions';
import { useMe } from './rights';
import { SecurityFrame } from './SecurityFrame';

type Protection = Schemas['ProtectionView'];
type ServerKey = Schemas['ServerKeyView'];
type Lock = Schemas['ServerKeyLockView'];
type Link = Schemas['ScannedLinkView'];

const KEY_STATES: Record<ServerKey['state'], { tone: Tone; words: string }> = {
  works: { tone: 'good', words: 'Works' },
  no_answer: { tone: 'warn', words: 'No answer' },
  locked: { tone: 'bad', words: 'Locked' },
};
const LINK_STATES: Record<Link['state'], { tone: Tone; words: string }> = {
  encrypted: { tone: 'good', words: 'Encrypted' },
  plain: { tone: 'bad', words: 'Not encrypted' },
  not_seen: { tone: 'warn', words: 'Not seen' },
};

const useProtection = () =>
  useRequest((signal) => unwrap(engine.GET('/api/v1/security/protection', { signal })), []);

export function ProtectionScreen() {
  const found = useProtection();
  return (
    <SecurityFrame active="/security/protection" me={useMe()}>
      <Load state={found} loadingLabel="Loading the key and the regions">
        {(now) => (
          <>
            <KeyCard now={now} onChanged={found.reload} />
            <RegionsCard now={now} onChanged={found.reload} />
            {now.regions.length > 0 && <PlacesCard now={now} onChanged={found.reload} />}
            <ScanCard />
          </>
        )}
      </Load>
    </SecurityFrame>
  );
}

// -- the key ------------------------------------------------------------------------------------------- //

function KeyCard({ now, onChanged }: { now: Protection; onChanged: () => void }) {
  return (
    <Card title="Key of this server">
      {now.key ? (
        <WithAService serverKey={now.key} locks={now.keys} onChanged={onChanged} />
      ) : (
        <div className="nx-stack">
          <p>
            {now.is_encrypted
              ? 'The key lies in the secret of this server. Whoever can read that secret can read the data.'
              : 'This server has no key, so the app encrypts nothing on it.'}
          </p>
          <p className="nx-hint">
            The key can also stay with your own key service. Then you can take it back at any time,
            and the data cannot be read any more. The person who runs this server sets that up. The
            steps are in <code>docs/customer-keys.md</code>.
          </p>
        </div>
      )}
    </Card>
  );
}

function WithAService(props: { serverKey: ServerKey; locks: Lock[]; onChanged: () => void }) {
  const { serverKey: key, onChanged } = props;
  const [busy, setBusy] = useState<'ask' | 'lock' | null>(null);
  const [said, setSaid] = useState<Problem | null>(null);
  const [locked, setLocked] = useState(false);

  async function run(what: 'ask' | 'lock', act: () => Promise<unknown>) {
    setBusy(what);
    setSaid(null);
    setLocked(false);
    try {
      await act();
      setLocked(what === 'lock');
      announce(what === 'lock' ? 'The key is locked again.' : 'The key service was asked.');
      onChanged();
    } catch (error) {
      setSaid(toProblem(error));
    } finally {
      setBusy(null);
    }
  }
  const minutes = Math.round(key.goes_on_seconds / 60);
  return (
    <div className="nx-stack">
      {key.problem && (
        <Notice tone={key.state === 'locked' ? 'bad' : 'warn'} title={key.problem}>
          {key.locks_at &&
            `Without an answer, the server locks its data at ${formatDateTime(key.locks_at)}. `}
          {key.next_step}
        </Notice>
      )}
      {key.not_changed && (
        <Notice tone="warn" title="The new key does not count yet.">
          {key.not_changed}
        </Notice>
      )}
      <KeyValueList
        items={[
          { label: 'State', value: <State {...KEY_STATES[key.state]} /> },
          { label: 'Key service', value: key.kind || 'None any more' },
          { label: 'Key', value: <code>{key.name}</code> },
          { label: 'Last yes', value: formatDateTime(key.last_yes_at) },
          ...(key.locked_at
            ? [{ label: 'Locked since', value: formatDateTime(key.locked_at) }]
            : []),
        ]}
      />
      <p className="nx-hint">
        The server asks every {key.asks_every_seconds} seconds. When the service says no, no stored
        file and no password can be read, work stops, and models are taken out of use. When it does
        not answer, the server goes on for {minutes} minutes first.
      </p>
      {said && <ErrorState problem={said} />}
      {locked && (
        <Notice tone="good" title="The key is locked again. Nothing had to stop.">
          Keep the older version of the key for as long as you keep backups of the database from
          before today.
        </Notice>
      )}
      <div className="nx-row">
        <Button
          busy={busy === 'ask'}
          onClick={() =>
            run('ask', () => unwrap(engine.POST('/api/v1/security/protection/key/ask')))
          }
        >
          Ask now
        </Button>
        {key.state !== 'locked' && (
          <Button
            busy={busy === 'lock'}
            onClick={() =>
              run('lock', () => unwrap(engine.POST('/api/v1/security/protection/key/lock-again')))
            }
          >
            Lock it with the newest version
          </Button>
        )}
      </div>
      {props.locks.length > 1 && <Locks locks={props.locks} />}
    </div>
  );
}

function Locks({ locks }: { locks: Lock[] }) {
  const columns: Array<Column<Lock>> = [
    { id: 'name', header: 'Key', cell: (row) => <code>{row.name}</code>, minWidth: 14, grow: 2 },
    { id: 'since', header: 'From', cell: (row) => formatDateTime(row.since), minWidth: 9 },
    {
      id: 'until',
      header: 'Until',
      cell: (row) => (row.until ? formatDateTime(row.until) : 'In use now'),
      minWidth: 9,
    },
  ];
  return (
    <>
      <p>A backup of the database opens only with the key that locked it on its day.</p>
      <DataTable
        label="Keys of this server until today"
        layout="fit"
        rows={locks}
        rowId={(row) => row.since}
        columns={columns}
        whenEmpty={null}
      />
    </>
  );
}

function State({ tone, words }: { tone: Tone; words: ReactNode }) {
  return <StatusLabel tone={tone}>{words}</StatusLabel>;
}

// -- the scan ------------------------------------------------------------------------------------------ //

function ScanCard() {
  const [found, setFound] = useState<Link[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function look() {
    setBusy(true);
    setProblem(null);
    try {
      const links = await unwrap(engine.POST('/api/v1/security/protection/scan'));
      setFound(links);
      const plain = links.filter((one) => one.state === 'plain').length;
      announce(plain ? `Not encrypted: ${plain}` : 'No connection without encryption was found.');
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }
  const columns: Array<Column<Link>> = [
    {
      id: 'title',
      header: 'Connection',
      cell: (row) => (
        <>
          {row.title} <br />
          <small>{row.address}</small>
        </>
      ),
      minWidth: 12,
      grow: 2,
    },
    {
      id: 'state',
      header: 'State',
      cell: (row) => <State {...LINK_STATES[row.state]} />,
      minWidth: 9,
    },
    { id: 'says', header: 'What the app saw', cell: (row) => row.says, minWidth: 14, grow: 3 },
  ];
  return (
    <Card
      title="Is every connection encrypted?"
      actions={
        <Button busy={busy} onClick={look}>
          Look now
        </Button>
      }
    >
      <div className="nx-stack">
        <p>
          The app looks at its database, its storage and each allowed address. It opens a connection
          to each of them, and sends no data.
        </p>
        {problem && <ErrorState problem={problem} />}
        {found && (
          <DataTable
            label="Connections of this server"
            layout="fit"
            rows={found}
            rowId={(row) => `${row.title} ${row.address}`}
            columns={columns}
            whenEmpty={<EmptyState title="There are no connections" />}
          />
        )}
      </div>
    </Card>
  );
}
