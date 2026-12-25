import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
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
  Load,
  Notice,
  type Problem,
  SidePanel,
  StatusLabel,
  TextField,
  toProblem,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { AudienceForm } from './AudienceFields';
import { asPage } from './requests';
import {
  audienceWords,
  documentsWords,
  gateWords,
  granteeWords,
  narrowedAddress,
  type SourceSharing,
  sourceAddress,
} from './sharing';
import { WhoList } from './WhoMaySee';

type Source = Schemas['SourceInfo'];
type Identity = Schemas['IdentityInfo'];

/** Sources of which nobody has said who may see their documents. */
export function MissingAudience({ sources }: { sources: readonly Source[] }) {
  const open = sources.filter((source) => source.needs_audience);
  if (open.length === 0) return null;
  return (
    <Notice tone="warn" title="Nobody has said who may see these documents.">
      <p>Until then they count as restricted. Open each source and enter it:</p>
      <ul>
        {open.map((source) => (
          <li key={source.id}>
            <Link to={sourceAddress(source)}>{source.name}</Link>
          </li>
        ))}
      </ul>
    </Notice>
  );
}

/** Somebody lost the access to a document, and nobody has dealt with it yet. */
export function NarrowedNotice({ projectId }: { projectId: string }) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/access/narrowed', {
          params: { query: { project_id: projectId, limit: 1 } },
          signal,
        }),
      ),
    [projectId],
  );
  if (state.status !== 'ready' || state.data.items.length === 0) return null;
  return (
    <Notice
      tone="warn"
      title="Fewer people may see some documents than before."
      action={<Link to={narrowedAddress(projectId)}>Show them</Link>}
    >
      Datasets and models that were made from them can still show what they contained.
    </Notice>
  );
}

/** Who may see the documents of a source, and what still needs a person (SRC-6). */
export function SharingCard({ source, onSaved }: { source: Source; onSaved: () => void }) {
  const [open, setOpen] = useState<'enter' | 'lists' | 'people' | null>(null);
  const close = () => setOpen(null);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/connections/{source_id}/access', {
          params: { path: { source_id: source.id } },
          signal,
        }),
      ),
    // Each sync asks the source again.
    [source.id, source.last_sync?.finished_at],
  );
  return (
    <Card
      title="Who may see the documents"
      actions={
        state.status === 'ready' &&
        !isMissing(state.data) && (
          <Button size="small" icon="edit" onClick={() => setOpen('enter')}>
            Enter by hand
          </Button>
        )
      }
    >
      <Load state={state} loadingLabel="Loading who may see the documents">
        {(sharing) => (
          <div className="nx-stack">
            <Missing sharing={sharing} onEnter={() => setOpen('enter')} />
            <KeyValueList
              items={items(source, sharing, {
                lists: () => setOpen('lists'),
                people: () => setOpen('people'),
              })}
            />
            <Dialog open={open === 'enter'} title="Who may see the documents" onClose={close}>
              <AudienceForm
                sourceId={source.id}
                sharing={sharing}
                onCancel={close}
                onSaved={() => {
                  close();
                  announce('Saved who may see the documents.');
                  state.reload();
                  onSaved();
                }}
              />
            </Dialog>
            <SidePanel open={open === 'lists'} title="Who may see the documents" onClose={close}>
              <Lists sharing={sharing} />
            </SidePanel>
            <SidePanel
              open={open === 'people'}
              size="large"
              title="People and groups of this source"
              onClose={close}
            >
              <Identities sourceId={source.id} onMatched={state.reload} />
            </SidePanel>
          </div>
        )}
      </Load>
    </Card>
  );
}

/** The notice asks for it, so the button at the top would be the same thing twice. */
const isMissing = (sharing: SourceSharing) =>
  sharing.needs_an_answer || (!sharing.source_tells && sharing.audience === 'not_said');

function Missing({ sharing, onEnter }: { sharing: SourceSharing; onEnter: () => void }) {
  const { problem, reasons, source_tells: tells } = sharing;
  return (
    <>
      {problem && (
        <Notice tone="warn" title={problem.message}>
          {problem.next_step} What was known before still counts.
        </Notice>
      )}
      {isMissing(sharing) && (
        <Notice
          tone="warn"
          title={
            tells
              ? `For ${documentsWords(sharing.unknown)}, nobody knows who may see them.`
              : 'This source cannot tell the app who may see its documents.'
          }
          action={
            <Button size="small" onClick={onEnter}>
              Enter who may see them
            </Button>
          }
        >
          <p>They count as restricted until somebody enters it.</p>
          {tells && (
            <ul>
              {reasons.map(({ message, count }) => (
                <li key={message}>
                  {message} ({documentsWords(count)})
                </li>
              ))}
            </ul>
          )}
        </Notice>
      )}
    </>
  );
}

function items(
  source: Source,
  sharing: SourceSharing,
  show: { lists: () => void; people: () => void },
) {
  const { source_tells: tells, lists, list_count: count } = sharing;
  const withButton = (words: string, action: string, onClick: () => void) => (
    <span className="nx-row">
      {words}
      <Button size="small" onClick={onClick}>
        {action}
      </Button>
    </span>
  );
  return [
    ...(tells ? [{ label: 'The source said it', value: documentsWords(sharing.known) }] : []),
    {
      label: 'Entered by hand',
      value: `${audienceWords(sharing)}${sharing.by_hand > 0 ? `. It counts for ${documentsWords(sharing.by_hand)}` : ''}`,
    },
    ...(sharing.unknown > 0
      ? [{ label: 'Not known', value: `${documentsWords(sharing.unknown)}, restricted` }]
      : []),
    ...(tells && count > 0
      ? [
          {
            label: 'Different lists',
            value: withButton(
              count === 1 && lists[0] ? listWords(lists[0]) : String(count),
              count === 1 ? 'Show the list' : 'Show the lists',
              show.lists,
            ),
          },
        ]
      : []),
    ...(count > 0
      ? [
          {
            label: 'Who they are at your sign-in service',
            value: withButton(
              sharing.open_matches === 0
                ? 'Known for everybody'
                : `Not known for ${sharing.open_matches}`,
              'Show the people and groups',
              show.people,
            ),
          },
        ]
      : []),
    ...(sharing.narrowed > 0
      ? [
          {
            label: 'Fewer people than before',
            value: (
              <span className="nx-row">
                {documentsWords(sharing.narrowed)}
                <Link to={narrowedAddress(source.project_id, source.id)}>
                  Show them, and what was made from them
                </Link>
              </span>
            ),
          },
        ]
      : []),
    ...(tells
      ? [
          {
            label: 'Last asked',
            value: sharing.checked_at
              ? formatDateTime(sharing.checked_at)
              : 'Not yet. Each sync asks the source',
          },
        ]
      : []),
  ];
}

const listWords = ({ gates }: SourceSharing['lists'][number]) =>
  gates.map((gate) => gateWords(gate)).join(', and also: ');

function Lists({ sharing }: { sharing: SourceSharing }) {
  const more = sharing.list_count - sharing.lists.length;
  return (
    <div className="nx-stack">
      {sharing.lists.map((one, index) => (
        <details key={index} open={sharing.lists.length === 1}>
          <summary>
            {documentsWords(one.count)}: {listWords(one)}
          </summary>
          <WhoList gates={one.gates} />
        </details>
      ))}
      {more > 0 && <p>These are the lists with the most documents. There are {more} more.</p>}
    </div>
  );
}

// Who somebody is at the sign-in service of the company

/** The people and groups with access. A group without a match can be matched here. */
export function Identities(props: { sourceId: string; onMatched: () => void }) {
  const { sourceId, onMatched } = props;
  const [onlyOpen, setOnlyOpen] = useState(false);
  const [chosen, setChosen] = useState<Identity | null>(null);
  const rows = useCursorRows<Identity>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/sources/connections/{source_id}/identities', {
            params: {
              path: { source_id: sourceId },
              query: { limit, only_open: onlyOpen, ...(cursor ? { cursor } : {}) },
            },
            signal,
          }),
        ),
      ),
    [sourceId, onlyOpen],
  );
  const columns: Array<Column<Identity>> = [
    {
      id: 'name',
      header: 'At the source',
      cell: ({ grantee }) => <span title={grantee.name}>{grantee.name}</span>,
      minWidth: 12,
      grow: 2,
    },
    { id: 'kind', header: 'What', cell: ({ grantee }) => granteeWords(grantee), minWidth: 9 },
    {
      id: 'login',
      header: 'At your sign-in service',
      cell: (row) => <Login identity={row} />,
      minWidth: 13,
      grow: 2,
    },
  ];
  return (
    <div className="nx-stack">
      <p>
        The app compares people by the email address that they sign in with, and groups by their ID
        or name. Where it cannot know who somebody is, a person has to say it. Nobody gets access
        through a guess.
      </p>
      <CheckboxField
        label="Only those who are not known"
        checked={onlyOpen}
        onChange={(value) => {
          setOnlyOpen(value);
          setChosen(null);
        }}
      />
      <DataTable
        label="People and groups"
        columns={columns}
        rows={rows}
        rowId={({ grantee }) => grantee.id}
        onOpenRow={setChosen}
        whenEmpty={
          <EmptyState title={onlyOpen ? 'Everybody is known' : 'No person and no group yet'} />
        }
      />
      {chosen && (
        <Match
          key={chosen.grantee.id}
          identity={chosen}
          onSaved={(saved) => {
            setChosen(saved);
            rows.reload();
            onMatched();
          }}
        />
      )}
    </div>
  );
}

function Login({ identity }: { identity: Identity }) {
  const { grantee, matched_by: by, is_there: isThere } = identity;
  if (grantee.kind === 'company' || grantee.kind === 'anyone') return <span>Everybody</span>;
  if (grantee.login) {
    return isThere === false ? (
      <StatusLabel tone="warn">{grantee.login}, not known there yet</StatusLabel>
    ) : (
      <span title={grantee.login}>{grantee.login}</span>
    );
  }
  if (by) return <span>Nobody there</span>;
  return <StatusLabel tone="warn">Not known</StatusLabel>;
}

function Match(props: { identity: Identity; onSaved: (saved: Identity) => void }) {
  const { identity, onSaved } = props;
  const { grantee, matched_by: by, matched_at: at, suggestion } = identity;
  const [login, setLogin] = useState(grantee.login ?? suggestion ?? '');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  if (grantee.kind === 'company' || grantee.kind === 'anyone') return null;
  const isPerson = grantee.kind === 'person';

  async function save(body: Schemas['NewMatch']) {
    setBusy(true);
    setProblem(null);
    try {
      const saved = await unwrap(
        engine.POST('/api/v1/sources/identities/{identity_id}/match', {
          params: { path: { identity_id: grantee.id } },
          body,
        }),
      );
      setLogin(saved.grantee.login ?? '');
      announce(`Saved who “${grantee.name}” is.`);
      onSaved(saved);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card title={`Who “${grantee.name}” is`}>
      <form
        className="nx-stack"
        onSubmit={(event) => {
          event.preventDefault();
          void save({ login: login.trim() || null, undo: false });
        }}
      >
        <TextField
          label={isPerson ? 'Email address at your sign-in service' : 'Name or ID of the group'}
          hint={
            suggestion && !by
              ? 'There is a group with the same name. Look whether the same people are in it.'
              : 'Your administrator knows it.'
          }
          value={login}
          onChange={setLogin}
          maxLength={254}
          spellCheck={false}
        />
        {problem && <ErrorState problem={problem} compact />}
        <div className="nx-row">
          <Button
            type="submit"
            variant="primary"
            busy={busy}
            blockedReason={login.trim() ? null : 'Write who it is first.'}
          >
            Save
          </Button>
          <Button onClick={() => void save({ login: null, undo: false })}>
            Nobody at your sign-in service
          </Button>
          {by && (
            <Button onClick={() => void save({ login: null, undo: true })}>
              Take back what was entered
            </Button>
          )}
        </div>
        {by && at && (
          <p>
            Entered by {by} on {formatDateTime(at)}.
          </p>
        )}
      </form>
    </Card>
  );
}
