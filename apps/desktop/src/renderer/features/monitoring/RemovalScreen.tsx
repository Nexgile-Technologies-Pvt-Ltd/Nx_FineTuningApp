/** One removal: the spellings, the plan, the decision, the work and the report (MON-9). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { useRights } from '../../app/rights';
import { saveFile } from '../../app/save-file';
import { ConfirmSpellings } from './ConfirmSpellings';
import { DecideRemoval } from './DecideRemoval';
import { CancelRemovalDialog, ChooseAgainDialog, EndWithRestDialog } from './RemovalDialogs';
import {
  byKind,
  CHOICE,
  layoutFor,
  OUTCOME,
  type Removal,
  type RemovalItem,
  type RemovalLine,
  type RemovalReport,
  STATE,
  TOUCHED,
} from './removals';
import { TOPICS } from './words';

export function RemovalScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/monitoring/removals/{removal_id}', {
          params: { path: { removal_id: id } },
          signal,
        }),
      ),
    [id],
  );
  useLiveReload(TOPICS, state.reload);
  return (
    <Load state={state} loadingLabel="Loading the removal">
      {(removal) => <RemovalPage removal={removal} reload={state.reload} />}
    </Load>
  );
}

type Open = { dialog: 'cancel' | 'end' } | { dialog: 'line'; line: RemovalLine };

function RemovalPage({ removal, reload }: { removal: Removal; reload: () => void }) {
  const { about, report } = removal;
  const can = useRights();
  const [open, setOpen] = useState<Open>();
  const mayBuild = can('build', about.project_id);
  const mayApprove = can('approve', about.project_id);
  const dialog = {
    removalId: about.id,
    onClose: () => setOpen(undefined),
    onSaved: () => {
      setOpen(undefined);
      reload();
    },
  };
  const isWorking = about.state === 'working';
  return (
    <div className="nx-stack">
      <PageHeader
        title={about.title}
        trail={<Link to="/monitoring/removals">Removals</Link>}
        actions={
          <>
            {removal.can_cancel && mayBuild && (
              <Button onClick={() => setOpen({ dialog: 'cancel' })}>Cancel the removal</Button>
            )}
            {report && <SaveReport removal={removal} />}
          </>
        }
      />
      <Now
        removal={removal}
        mayBuild={mayBuild}
        onEnd={mayApprove ? () => setOpen({ dialog: 'end' }) : undefined}
        reload={reload}
      />
      <Held items={removal.items} />
      {about.state === 'to_confirm' && (
        <ConfirmSpellings
          removal={removal}
          mayConfirm={can('review', about.project_id)}
          onDone={reload}
        />
      )}
      {report && <Report report={report} />}
      {removal.searched_at && about.state !== 'to_confirm' && <Plan removal={removal} />}
      {about.state === 'to_decide' && removal.searched_at && (
        <DecideRemoval
          key={removal.searched_at}
          removal={removal}
          mayDecide={mayApprove}
          onDone={reload}
        />
      )}
      {isWorking && removal.lines.length > 0 && (
        <Lines
          lines={removal.lines}
          onChange={mayApprove ? (line) => setOpen({ dialog: 'line', line }) : undefined}
        />
      )}
      {open?.dialog === 'cancel' && <CancelRemovalDialog {...dialog} />}
      {open?.dialog === 'end' && <EndWithRestDialog {...dialog} />}
      {open?.dialog === 'line' && <ChooseAgainDialog line={open.line} {...dialog} />}
    </div>
  );
}

function Now(props: {
  removal: Removal;
  mayBuild: boolean;
  onEnd?: () => void;
  reload: () => void;
}) {
  const { removal, mayBuild, onEnd, reload } = props;
  const { about } = removal;
  const path = { params: { path: { removal_id: about.id } } };
  const facts: { label: string; value: ReactNode }[] = [
    { label: 'Asked by', value: `${about.asked_by}, ${formatDateTime(about.asked_at)}` },
  ];
  if (removal.request) facts.push({ label: 'The request', value: removal.request });
  if (removal.decided_by) {
    const when = formatDateTime(removal.decided_at);
    facts.push(
      { label: 'Decided by', value: `${removal.decided_by}, ${when}` },
      { label: 'Reason', value: removal.decision_reason },
    );
  }
  if (about.risk_until) {
    facts.push({ label: 'Risk accepted until', value: formatDateTime(about.risk_until) });
  }
  if (removal.end_reason) facts.push({ label: 'How it ended', value: removal.end_reason });
  return (
    <Card title="Now">
      <p>
        <StatusLabel tone={STATE[about.state].tone}>{STATE[about.state].words}</StatusLabel>{' '}
        {about.ended_at && formatDateTime(about.ended_at)}
      </p>
      {about.state === 'searching' && (
        <p>
          The app reads the documents, datasets and test cases of the project. It changes nothing.
        </p>
      )}
      {about.waits_for && (
        <div className="monitoring-next">
          <p>{about.waits_for}</p>
          {about.next_step && <p>{about.next_step}</p>}
        </div>
      )}
      <div className="monitoring-alert-actions">
        {removal.screen_path && about.state === 'working' && (
          <Link to={removal.screen_path}>Open the place</Link>
        )}
        {about.state === 'working' && about.waits_for && mayBuild && (
          <Act
            label="Try again now"
            act={() =>
              unwrap(engine.POST('/api/v1/monitoring/removals/{removal_id}/try-again', path))
            }
            onDone={reload}
          />
        )}
        {removal.has_rest && onEnd && <Button onClick={onEnd}>End it with a reason</Button>}
        {about.state === 'to_decide' && mayBuild && (
          <Act
            label="Search again"
            act={() =>
              unwrap(engine.POST('/api/v1/monitoring/removals/{removal_id}/search-again', path))
            }
            onDone={reload}
          />
        )}
      </div>
      <KeyValueList items={facts} />
    </Card>
  );
}

function Act(props: { label: string; act: () => Promise<unknown>; onDone: () => void }) {
  const { label, act, onDone } = props;
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>();

  async function run() {
    setBusy(true);
    setProblem(undefined);
    try {
      await act();
      onDone();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button icon="refresh" busy={busy} onClick={run}>
        {label}
      </Button>
      {problem && <ErrorState problem={problem} compact />}
    </>
  );
}

/** A hold and a removal contradict each other, and the hold wins. */
function Held({ items }: { items: readonly RemovalItem[] }) {
  const held = items.filter((it) => it.item.held && it.outcome === 'open');
  if (held.length === 0) return null;
  return (
    <Notice
      tone="warn"
      title="A legal hold protects some of this"
      action={<Link to="/security/time-limits">Open the legal holds</Link>}
    >
      <p>
        The hold comes first, so nothing is deleted before it ends. You can decide already. The
        removal then begins by itself.
      </p>
      <ul className="monitoring-why">
        {held.map((it) => (
          <li key={`${it.item.kind} ${it.item.id}`}>
            {it.item.name}: {it.item.held}
          </li>
        ))}
      </ul>
    </Notice>
  );
}

const STILL_THERE: ReadonlySet<RemovalItem['outcome']> = new Set(['open', 'kept', 'left']);

const COLUMNS: ReadonlyArray<Column<RemovalItem>> = [
  { id: 'kind', header: 'What', cell: (it) => TOUCHED[it.item.kind], minWidth: 8 },
  {
    id: 'name',
    header: 'Name',
    cell: (it) => (
      <>
        {it.item.name}
        {it.item.is_in_service && STILL_THERE.has(it.outcome) && (
          <div className="monitoring-quiet">In service</div>
        )}
      </>
    ),
    grow: 2,
    minWidth: 12,
  },
  { id: 'why', header: 'Why', cell: whyOf, grow: 2, minWidth: 12 },
  { id: 'outcome', header: 'State', cell: outcomeOf, grow: 2, minWidth: 12 },
];

function whyOf({ item }: RemovalItem) {
  const isPart = item.kind === 'dataset' && item.total > 0;
  return (
    <>
      {item.why}
      {isPart && (
        <div className="monitoring-quiet">
          {formatNumber(item.count)} of {formatNumber(item.total)} rows
        </div>
      )}
      {item.since && item.kind === 'copy' && (
        <div className="monitoring-quiet">{formatDateTime(item.since)}</div>
      )}
    </>
  );
}

function outcomeOf(it: RemovalItem) {
  const { words, tone } = OUTCOME[it.outcome];
  return (
    <>
      <StatusLabel tone={tone}>{words}</StatusLabel>
      {it.at && <div className="monitoring-quiet">{formatDateTime(it.at)}</div>}
      {it.detail && <div>{it.detail}</div>}
      {it.left.map((says) => (
        <div key={says}>{says}</div>
      ))}
    </>
  );
}

function Plan({ removal }: { removal: Removal }) {
  const items = [...removal.items].sort(byKind);
  return (
    <Card title="What is affected">
      <p className="monitoring-quiet">Last search: {formatDateTime(removal.searched_at)}</p>
      <DataTable
        label="What is affected"
        layout={layoutFor(items)}
        columns={COLUMNS}
        rows={items}
        rowId={(it) => `${it.item.kind} ${it.item.id}`}
        whenEmpty={<EmptyState title="Nothing in this project is affected" />}
      />
      {removal.notes.length > 0 && !removal.report && (
        <>
          <h3>What the app cannot search or delete</h3>
          <ul className="monitoring-why">
            {removal.notes.map((it) => (
              <li key={it.what}>
                <strong>{it.what}:</strong> {it.why}
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}

function Lines(props: { lines: readonly RemovalLine[]; onChange?: (line: RemovalLine) => void }) {
  const { lines, onChange } = props;
  const columns: Column<RemovalLine>[] = [
    { id: 'name', header: 'Model line', cell: (it) => it.line_name, grow: 2, minWidth: 11 },
    { id: 'count', header: 'Versions', cell: (it) => formatNumber(it.versions), minWidth: 5 },
    {
      id: 'choice',
      header: 'Decision',
      cell: (it) => (
        <>
          {it.choice && CHOICE[it.choice].label}
          {it.until && <div className="monitoring-quiet">Until {formatDateTime(it.until)}</div>}
        </>
      ),
      grow: 2,
      minWidth: 12,
    },
    {
      id: 'refresh',
      header: 'New version',
      cell: (it) =>
        it.refresh_id && (
          <Link to={`/monitoring/lines/${it.line_id}/refresh`}>Open its refresh</Link>
        ),
      minWidth: 9,
    },
  ];
  if (onChange) {
    columns.push({
      id: 'change',
      header: 'Change it',
      cell: (it) => (
        <Button variant="quiet" onClick={() => onChange(it)}>
          Choose another way
        </Button>
      ),
      minWidth: 11,
    });
  }
  return (
    <Card title="Model lines that still have affected versions">
      <DataTable
        label="Model lines that still have affected versions"
        layout="fit"
        columns={columns}
        rows={lines}
        rowId={(it) => it.line_id}
      />
    </Card>
  );
}

type Stay = RemovalReport['stays'][number];

const STAYS: ReadonlyArray<Column<Stay>> = [
  { id: 'what', header: 'What stays', cell: (it) => it.what, grow: 1, minWidth: 11 },
  { id: 'why', header: 'Why', cell: (it) => it.why, grow: 3, minWidth: 16 },
  {
    id: 'until',
    header: 'Until',
    cell: (it) => (it.until ? formatDateTime(it.until) : 'No known day'),
    minWidth: 9,
  },
];

function Report({ report }: { report: RemovalReport }) {
  return (
    <Card title="Report">
      <p>
        {report.is_clean ? (
          <StatusLabel tone="good">The last search found nothing more</StatusLabel>
        ) : (
          <StatusLabel tone="bad">Not everything could be deleted</StatusLabel>
        )}{' '}
        {formatDateTime(report.searched_at)}
      </p>
      <p>
        {report.deleted === 0
          ? 'Nothing was deleted.'
          : `${formatNumber(report.deleted)} of the things below were deleted or changed.`}
      </p>
      <DataTable
        label="What stays"
        layout="fit"
        columns={STAYS}
        rows={report.stays}
        rowId={(it) => `${it.what} ${it.why} ${it.since ?? ''}`}
        whenEmpty={<EmptyState title="Nothing stays" />}
      />
    </Card>
  );
}

function SaveReport({ removal }: { removal: Removal }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>();

  async function save() {
    setBusy(true);
    setProblem(undefined);
    try {
      const page = await unwrap(
        engine.GET('/api/v1/monitoring/removals/{removal_id}/report', {
          params: { path: { removal_id: removal.about.id } },
          parseAs: 'text',
        }),
      );
      const title = removal.about.title.replace(/[\\/:*?"<>|]/g, ' ').trim();
      const name = `Removal ${title}.html`;
      const saved = await saveFile(name, new Blob([String(page)], { type: 'text/html' }));
      announce(saved ? `Saved ${name}.` : 'Nothing was saved.');
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button icon="download" busy={busy} onClick={save}>
        Save the report
      </Button>
      {problem && <ErrorState problem={problem} compact />}
    </>
  );
}
