/** What newer lists changed, whom it affects, and what the owner decides about it (CAT-6). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  FileDrop,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { toBase64 } from './base64';
import { ChangeCard } from './ChangeCard';
import { ListAddress } from './ListAddress';
import { useAction } from './useAction';
import { formatDay, NotLegalAdvice, Source, type TakenList, type Updates } from './words';

const DAY = 24 * 60 * 60 * 1000;
const SHOWN = 10;

const SOURCES: Record<Updates['in_use']['source'], string> = {
  app: 'It came with this version of the app',
  file: 'From a file',
  address: 'From the saved address',
};

export function ChangesScreen() {
  const [choosing, setChoosing] = useState(false);
  const [taken, setTaken] = useState<TakenList | null>(null);
  const [shown, setShown] = useState(SHOWN);
  const updates = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/catalogue/updates', { signal })),
    [],
  );
  const reload = () => 'reload' in updates && updates.reload();
  useLiveReload(['catalogue.terms_changed'], reload);

  function took(result: TakenList) {
    setChoosing(false);
    setTaken(result);
    announce(takenWords(result));
    reload();
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title="Changes to licences and terms"
        trail={<Link to="/catalogue">Model catalogue</Link>}
        actions={
          <Button icon="upload" onClick={() => setChoosing(true)}>
            Take a list from a file
          </Button>
        }
      >
        The app reads licences, terms and retirement dates from a signed list. A newer list never
        switches anything off: what answers real users goes on until you decide.
      </PageHeader>
      {taken && (
        <Notice tone={taken.warning_count > 0 ? 'warn' : 'good'} title={takenWords(taken)}>
          {taken.unknown_models.length > 0 && (
            <p>
              The list also has {plural(taken.unknown_models.length, 'model', 'models')} that a new
              version of the app brings: {taken.unknown_models.join(', ')}.
            </p>
          )}
        </Notice>
      )}
      <Load state={updates} loadingLabel="Loading the changes">
        {(all) => (
          <>
            <InUse updates={all} onTaken={took} onChanged={reload} />
            <Soon rows={all.soon} />
            <section className="nx-stack" aria-label="Changes">
              {all.changes.length === 0 && (
                <Card title="Changes">
                  <EmptyState title="Nothing has changed yet">
                    When a newer list says something else about a licence, the terms of a provider
                    or a retirement date, it is shown here with the model lines, datasets and routes
                    that it is about.
                  </EmptyState>
                </Card>
              )}
              {all.changes.slice(0, shown).map((change) => (
                <ChangeCard
                  key={change.id}
                  change={change}
                  takenBack={all.changes.find((one) => one.id === change.takes_back)}
                  takenBackBy={all.changes.find((one) => one.takes_back === change.id)}
                  onDecided={reload}
                />
              ))}
            </section>
            {all.changes.length > shown && (
              <div>
                <Button onClick={() => setShown((old) => old + SHOWN)}>Show older changes</Button>
              </div>
            )}
            <NotLegalAdvice />
          </>
        )}
      </Load>
      <Dialog open={choosing} title="Take a list from a file" onClose={() => setChoosing(false)}>
        <FromFile onTaken={took} />
      </Dialog>
    </div>
  );
}

function takenWords(result: TakenList): string {
  const day = formatDay(result.released_on);
  if (!result.is_new) return `The app already uses the list from ${day}.`;
  if (result.change_count === 0) return `The list from ${day} is in use. It changes nothing.`;
  return `The list from ${day} is in use. It brings ${plural(result.change_count, 'change', 'changes')}.`;
}

function InUse(props: {
  updates: Updates;
  onTaken: (result: TakenList) => void;
  onChanged: () => void;
}) {
  const { in_use: list, is_old: isOld, lists, address } = props.updates;
  const age = Math.max(
    0,
    Math.floor((Date.now() - Date.parse(`${list.released_on}T00:00:00Z`)) / DAY),
  );
  return (
    <Card title="List in use">
      {isOld && (
        <Notice tone="warn" title="This list is more than 90 days old">
          Licences and terms may have changed since then. Take a newer list from a file, or update
          the app.
        </Notice>
      )}
      <KeyValueList
        items={[
          {
            label: 'Made on',
            value: `${formatDay(list.released_on)}, ${age === 0 ? 'today' : `${plural(age, 'day', 'days')} ago`}`,
          },
          { label: 'Where from', value: SOURCES[list.source] },
          { label: 'In use since', value: formatDateTime(list.taken_at) },
          { label: 'Earlier lists', value: String(lists.length - 1) },
        ]}
      />
      <ListAddress address={address} onTaken={props.onTaken} onChanged={props.onChanged} />
    </Card>
  );
}

function Soon({ rows }: { rows: Updates['soon'] }) {
  if (rows.length === 0) {
    return <p className="nx-hint">No model on the list is switched off within 90 days.</p>;
  }
  return (
    <Card title="Switched off soon">
      <DataTable
        label="Models that are switched off within 90 days"
        layout="fit"
        rows={rows}
        rowId={(row) => row.model_id}
        columns={[
          {
            id: 'model',
            header: 'Model',
            cell: (row) => (
              <Link to={`/catalogue/models/${encodeURIComponent(row.model_id)}`}>
                {row.model_name}
              </Link>
            ),
          },
          {
            id: 'day',
            header: 'Switched off on',
            cell: (row) => (
              <StatusLabel tone="warn">
                {row.source_url ? (
                  <Source url={row.source_url}>{formatDay(row.retires_on)}</Source>
                ) : (
                  formatDay(row.retires_on)
                )}
              </StatusLabel>
            ),
          },
          {
            id: 'lines',
            header: 'Model lines that use it',
            grow: 2,
            cell: (row) => row.line_names.join(', ') || 'None',
          },
        ]}
      />
    </Card>
  );
}

function FromFile({ onTaken }: { onTaken: (result: TakenList) => void }) {
  const send = useAction(async (file: File) => {
    onTaken(
      await unwrap(
        engine.POST('/api/v1/catalogue/updates', {
          body: { content_base64: await toBase64(file) },
        }),
      ),
    );
  });
  return (
    <div className="nx-stack">
      <p>
        For a computer without internet: get the file on another computer, and carry it here. The
        app checks our signature, so a file that somebody changed is refused.
      </p>
      <FileDrop
        label="List of models"
        multiple={false}
        maxBytes={8 * 1024 * 1024}
        onFiles={([file]) => file && send.run(file)}
      >
        {send.busy && <p role="status">Checking the file</p>}
      </FileDrop>
      {send.problem && <ErrorState problem={send.problem} compact />}
    </div>
  );
}
