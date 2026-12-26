/** Released versions in accounts at Amazon, and in clusters of the customer (SRV-9). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  Load,
  Notice,
  PageHeader,
  type Problem,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { JobLink } from '../../app/JobTray';
import { useRightSomewhere, useRights } from '../../app/rights';
import './chat.css';
import { CopyDetails } from './OutsideCopy';
import { PlaceDialog } from './OutsidePlace';
import { SendDialog } from './OutsideSend';
import { copyState, type OutsideCopy, type OutsidePlace, PLACES } from './words';

const LOOK_MS = { moving: 2_000, quiet: 20_000 };

export function OutsideScreen({ projectId = null }: ScreenProps) {
  const [search, setSearch] = useSearchParams();
  const places = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/serving/places', { signal })),
    [],
  );
  const copies = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/serving/outside', {
          params: { query: projectId ? { project_id: projectId } : {} },
          signal,
        }),
      ),
    [projectId],
  );
  const { reload } = copies;
  const working = copies.status === 'ready' ? copies.data.items.filter((it) => it.job_id) : [];
  const count = working.length;
  useEffect(() => {
    const timer = setInterval(reload, count ? LOOK_MS.moving : LOOK_MS.quiet);
    return () => clearInterval(timer);
  }, [count, reload]);

  const before = useRef(0);
  useEffect(() => {
    if (count < before.current) announce('The work on a copy has ended.');
    before.current = count;
  }, [count]);

  function look() {
    places.reload();
    copies.reload();
  }

  // The page of a model line leads here with `?line=`.
  const line = search.get('line');
  const known = places.status === 'ready' ? places.data.items : [];
  return (
    <div className="nx-stack">
      <PageHeader title="Other places">
        A released version can also answer in an account of yours at Amazon, or in a cluster of
        yours. Then its files and the texts of its questions go there, and it costs money there
        until you remove it.
      </PageHeader>
      <Load state={copies} loadingLabel="Loading the copies">
        {({ items }) => (
          <Copies
            copies={items}
            places={known}
            line={line}
            onChanged={look}
            onSendEnds={() => line && setSearch({}, { replace: true })}
          />
        )}
      </Load>
      <Load state={places} loadingLabel="Loading the places">
        {({ items }) => <Places places={items} onChanged={look} />}
      </Load>
    </div>
  );
}

// --- the copies ---

type Asked = 'check' | 'remove' | 'again' | 'dismiss';

interface CopiesProps {
  copies: OutsideCopy[];
  places: OutsidePlace[];
  line: string | null;
  onChanged: () => void;
  onSendEnds: () => void;
}

function Copies({ copies, places, line, onChanged, onSendEnds }: CopiesProps) {
  const can = useRights();
  const maySend = useRightSomewhere()('approve');
  const [sending, setSending] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [leaving, setLeaving] = useState<OutsideCopy | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [withRemoved, setWithRemoved] = useState(false);
  const removed = copies.filter((it) => it.state === 'removed').length;
  const rows = withRemoved ? copies : copies.filter((it) => it.state !== 'removed');
  const shown = copies.find((it) => it.id === open);

  async function ask(copy: OutsideCopy, action: Asked, evenIfUsed = false) {
    const path = { copy_id: copy.id };
    if (action === 'dismiss') {
      await unwrap(engine.DELETE('/api/v1/serving/outside/{copy_id}', { params: { path } }));
      announce('The copy is not in the list any more.');
    } else {
      await unwrap(
        engine.POST('/api/v1/serving/outside/{copy_id}/{action}', {
          params: { path: { ...path, action }, query: evenIfUsed ? { even_if_used: true } : {} },
        }),
      );
    }
    onChanged();
  }

  async function start(copy: OutsideCopy, action: Asked) {
    setProblem(null);
    try {
      await ask(copy, action);
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <Card
      title="Copies"
      actions={
        <>
          {removed > 0 && (
            <Button variant="quiet" onClick={() => setWithRemoved(!withRemoved)}>
              {withRemoved ? 'Hide removed ones' : `Show ${removed} removed`}
            </Button>
          )}
          {maySend && (
            <Button
              icon="add"
              variant="primary"
              blockedReason={places.length === 0 ? 'Add a place first.' : null}
              onClick={() => setSending(true)}
            >
              Send a version
            </Button>
          )}
        </>
      }
    >
      {problem && <ErrorState problem={problem} compact />}
      <DataTable
        label="Copies"
        layout="fit"
        rows={rows}
        rowId={(it) => it.id}
        whenEmpty={
          <EmptyState title="No copy at another place">
            All versions answer only here. That is the usual way.
          </EmptyState>
        }
        columns={[
          {
            id: 'version',
            header: 'Version',
            cell: (it) => (
              <>
                <Link to={`/registry/versions/${it.version_id}`}>{it.version_name}</Link>
                <div className="nx-hint" dir="auto">
                  {it.line_name}
                </div>
              </>
            ),
          },
          {
            id: 'place',
            header: 'Place',
            cell: (it) => (
              <>
                <div dir="auto">{it.place_name}</div>
                <div className="nx-hint">
                  {PLACES[it.place_kind]}, {it.region}
                </div>
              </>
            ),
          },
          { id: 'state', header: 'State', grow: 2, cell: (it) => <State copy={it} /> },
          {
            id: 'digest',
            header: 'Digest',
            cell: (it) => (it.digest ? <code>{it.digest.slice(0, 12)}</code> : 'Not sent yet'),
          },
          {
            id: 'checked',
            header: 'Last check',
            cell: (it) => (it.checked_at ? formatDateTime(it.checked_at) : 'Never'),
          },
          {
            id: 'do',
            header: 'Change',
            minWidth: 14,
            cell: (it) => (
              <Actions
                copy={it}
                mayChange={can('approve', it.project_id)}
                onOpen={() => setOpen(it.id)}
                onLeave={() => setLeaving(it)}
                onStart={(action) => void start(it, action)}
              />
            ),
          },
        ]}
      />
      {maySend && (sending || line !== null) && places.length > 0 && (
        <SendDialog
          places={places}
          line={line}
          onSent={onChanged}
          onClose={() => {
            setSending(false);
            onSendEnds();
          }}
        />
      )}
      {shown && <CopyDetails copy={shown} onClose={() => setOpen(null)} />}
      {leaving && (
        <RemoveCopy
          copy={leaving}
          onRemove={(evenIfUsed) => ask(leaving, 'remove', evenIfUsed)}
          onClose={() => setLeaving(null)}
        />
      )}
    </Card>
  );
}

interface RemoveProps {
  copy: OutsideCopy;
  onRemove: (evenIfUsed: boolean) => Promise<void>;
  onClose: () => void;
}

/** The app looks who uses the copy only when somebody really wants to remove it. */
function RemoveCopy({ copy, onRemove, onClose }: RemoveProps) {
  const [isUsed, setIsUsed] = useState(false);
  return (
    <ConfirmDialog
      open
      danger
      title={`Remove ${copy.version_name} from “${copy.place_name}”?`}
      confirmLabel={isUsed ? 'Remove it anyway' : 'Remove it there'}
      cancelLabel="Keep it"
      onConfirm={async () => {
        try {
          await onRemove(isUsed);
        } catch (error) {
          setIsUsed(toProblem(error).code === 'serving.copy_used');
          throw error; // The question stays open and shows it.
        }
      }}
      onClose={onClose}
    >
      It stops answering at once. Then the app deletes its files and everything else that it has
      made there. The version itself stays here. If something cannot be deleted, you see what is
      left.
    </ConfirmDialog>
  );
}

function State({ copy }: { copy: OutsideCopy }) {
  const { tone, word } = copyState(copy);
  const why = copy.closed_because ?? copy.reason;
  return (
    <>
      <StatusLabel tone={tone}>{word}</StatusLabel>{' '}
      {copy.job_id && <JobLink id={copy.job_id}>Look at the work</JobLink>}
      {why && (
        <div className="nx-hint sv-text">
          {why} {!copy.closed_because && copy.next_step}
        </div>
      )}
      {copy.differences.length > 0 && (
        <div className="nx-hint">See the details. Then remove it and send the version again.</div>
      )}
      {copy.state === 'left' && (
        <div className="nx-hint sv-text">Still there: {copy.left.join(' ')}</div>
      )}
    </>
  );
}

interface ActionsProps {
  copy: OutsideCopy;
  mayChange: boolean;
  onOpen: () => void;
  onLeave: () => void;
  onStart: (action: Asked) => void;
}

function Actions({ copy, mayChange, onOpen, onLeave, onStart }: ActionsProps) {
  const name = `${copy.version_name} at “${copy.place_name}”`;
  const isFree = mayChange && !copy.job_id;
  return (
    <div className="sv-foot">
      <Button size="small" aria-label={`Details of ${name}`} onClick={onOpen}>
        Details
      </Button>
      {isFree && copy.state === 'ready' && (
        <Button size="small" aria-label={`Check ${name}`} onClick={() => onStart('check')}>
          Check
        </Button>
      )}
      {isFree && copy.state === 'failed' && (
        <Button size="small" aria-label={`Try ${name} again`} onClick={() => onStart('again')}>
          Try again
        </Button>
      )}
      {isFree && copy.state !== 'removed' && copy.state !== 'removing' && (
        <Button size="small" variant="quiet" aria-label={`Remove ${name}`} onClick={onLeave}>
          {copy.state === 'left' ? 'Try again' : 'Remove'}
        </Button>
      )}
      {isFree && copy.state === 'left' && (
        <Button
          size="small"
          variant="quiet"
          aria-label={`I look after what is left of ${name}`}
          onClick={() => onStart('dismiss')}
        >
          I look after the rest
        </Button>
      )}
    </div>
  );
}

// --- the places ---

function Places({ places, onChanged }: { places: OutsidePlace[]; onChanged: () => void }) {
  const mayChange = useRights()('manage', null);
  const [open, setOpen] = useState<OutsidePlace | 'new' | null>(null);
  const [leaving, setLeaving] = useState<OutsidePlace | null>(null);
  const [tried, setTried] = useState<{ place: OutsidePlace; missing: string[] } | null>(null);
  const [trying, setTrying] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function tryIt(place: OutsidePlace) {
    setProblem(null);
    setTried(null);
    setTrying(place.id);
    try {
      const { missing_rights: missing } = await unwrap(
        engine.POST('/api/v1/serving/places/{place_id}/try', {
          params: { path: { place_id: place.id } },
        }),
      );
      setTried({ place, missing });
      announce(missing.length ? 'Permissions are missing.' : 'The account works.');
    } catch (error) {
      setProblem(toProblem(error));
    }
    setTrying(null);
  }

  return (
    <Card
      title="Places"
      actions={
        mayChange && (
          <Button icon="add" onClick={() => setOpen('new')}>
            Add a place
          </Button>
        )
      }
    >
      {problem && <ErrorState problem={problem} compact />}
      {tried &&
        (tried.missing.length ? (
          <Notice
            tone="bad"
            title={`The account of “${tried.place.name}” lacks ${tried.missing.length === 1 ? 'a permission' : 'permissions'}: ${tried.missing.join(', ')}.`}
          >
            Open the place with Change. There you find what its administrator has to allow.
          </Notice>
        ) : (
          <Notice tone="good" title={`The account of “${tried.place.name}” works.`}>
            It has every permission that the app can ask for without making something there.
          </Notice>
        ))}
      <DataTable
        label="Places"
        layout="fit"
        rows={places}
        rowId={(it) => it.id}
        whenEmpty={
          <EmptyState title="No place yet">
            {mayChange
              ? 'Add an account at Amazon Bedrock or Amazon SageMaker, or a cluster of yours. Nothing is sent when you add it.'
              : 'An Admin can add an account at Amazon or a cluster here.'}
          </EmptyState>
        }
        columns={[
          { id: 'name', header: 'Place', cell: (it) => <span dir="auto">{it.name}</span> },
          { id: 'kind', header: 'Kind', cell: (it) => PLACES[it.kind] },
          { id: 'region', header: 'Region', cell: (it) => it.region },
          { id: 'gpu', header: 'In the price book', cell: (it) => it.gpu },
          { id: 'copies', header: 'Copies', cell: (it) => it.copies },
          ...(mayChange
            ? [
                {
                  id: 'do',
                  header: 'Change',
                  minWidth: 14,
                  cell: (it: OutsidePlace) => (
                    <div className="sv-foot">
                      <Button
                        size="small"
                        busy={trying === it.id}
                        aria-label={`Try the account of “${it.name}”`}
                        onClick={() => void tryIt(it)}
                      >
                        Try
                      </Button>
                      <Button
                        size="small"
                        aria-label={`Change “${it.name}”`}
                        onClick={() => setOpen(it)}
                      >
                        Change
                      </Button>
                      <Button
                        size="small"
                        variant="quiet"
                        aria-label={`Forget “${it.name}”`}
                        blockedReason={it.copies ? 'Remove its copies first.' : null}
                        onClick={() => setLeaving(it)}
                      >
                        Forget
                      </Button>
                    </div>
                  ),
                },
              ]
            : []),
        ]}
      />
      {open && (
        <PlaceDialog
          place={open === 'new' ? null : open}
          onSaved={onChanged}
          onClose={() => setOpen(null)}
        />
      )}
      {leaving && (
        <ConfirmDialog
          open
          danger
          title={`Forget the place “${leaving.name}”?`}
          confirmLabel="Forget it"
          cancelLabel="Keep it"
          onConfirm={async () => {
            await unwrap(
              engine.DELETE('/api/v1/serving/places/{place_id}', {
                params: { path: { place_id: leaving.id } },
              }),
            );
            onChanged();
          }}
          onClose={() => setLeaving(null)}
        >
          The app deletes its key from this computer and takes back the connections that it had
          allowed. Nothing changes at the place itself.
        </ConfirmDialog>
      )}
    </Card>
  );
}
