/** Test cases that rest on a changed document: an expert decides about each one (MON-7). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  PageHeader,
  type Problem,
  plural,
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
import { CaseCard } from './CaseCard';
import { ApplyDialog, AskModelDialog, OpenBlindDialog } from './CaseDialogs';
import { type CaseWatch, decisionWords, type Suggestion } from './cases';
import { TOPICS } from './words';

export function CasesScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const path = { line_id: id };
  const state = useRequest(
    async (signal) => {
      const [line, cases] = await Promise.all([
        unwrap(engine.GET('/api/v1/monitoring/lines/{line_id}', { params: { path }, signal })),
        unwrap(
          engine.GET('/api/v1/monitoring/lines/{line_id}/test-cases', { params: { path }, signal }),
        ),
      ]);
      return { name: line.line_name, projectId: line.project_id, ...cases };
    },
    [id],
  );
  useLiveReload(TOPICS, state.reload);
  return (
    <Load state={state} loadingLabel="Loading the test cases">
      {(loaded) => <CasesPage {...loaded} reload={state.reload} />}
    </Load>
  );
}

interface PageProps {
  name: string;
  projectId: string;
  watch: CaseWatch;
  items: readonly Suggestion[];
  reload: () => void;
}

type Open = { dialog: 'apply' | 'blind' } | { dialog: 'model'; ids: readonly string[] };

function CasesPage({ name, projectId, watch, items, reload }: PageProps) {
  const can = useRights();
  const [open, setOpen] = useState<Open>();
  const [model, setModel] = useState('');
  const mayDecide = can('set_rules', projectId);

  const waiting = items.filter((it) => it.state === 'open');
  const cases = waiting.filter((it) => it.kind !== 'add');
  const urgent = cases.filter((it) => it.rank !== 'wording');
  const wording = cases.filter((it) => it.rank === 'wording');
  const rules = waiting.filter((it) => it.kind === 'add');
  const decided = items.filter((it) => it.state === 'accepted');
  const earlier = items.filter((it) => it.state === 'applied' || it.state === 'declined');
  const withoutDraft = urgent.filter((it) => it.kind === 'change' && !it.draft && !it.writing_with);

  const dialog = {
    lineId: watch.line_id,
    onClose: () => setOpen(undefined),
    onDone: () => {
      setOpen(undefined);
      reload();
    },
  };
  const cards = {
    mayDecide,
    onAskModel: (it: Suggestion) => setOpen({ dialog: 'model', ids: [it.id] }),
    onDecided: reload,
  };

  return (
    <div className="nx-stack">
      <PageHeader
        title={`Test cases of ${name}`}
        trail={<Link to={`/monitoring/lines/${watch.line_id}`}>Checks of {name}</Link>}
        actions={can('review', projectId) && <LookAgain lineId={watch.line_id} onDone={reload} />}
      >
        When a document changes, some test cases may ask for the old rule. The app finds them
        without a model, and an expert decides. No case changes by itself.
      </PageHeader>

      <Notes
        watch={watch}
        action={
          can('read_blind_test', projectId) && (
            <Button onClick={() => setOpen({ dialog: 'blind' })}>Open them</Button>
          )
        }
      />

      {decided.length > 0 && (
        <Card
          title="Decided, not in the test set yet"
          actions={
            mayDecide && (
              <Button variant="primary" onClick={() => setOpen({ dialog: 'apply' })}>
                Put {plural(decided.length, 'decision', 'decisions')} into the test set
              </Button>
            )
          }
        >
          <DecidedTable
            label="Decided, not in the test set yet"
            items={decided}
            mayDecide={mayDecide}
            onChanged={reload}
          />
        </Card>
      )}

      <h2>To decide{urgent.length > 0 && ` (${formatNumber(urgent.length)})`}</h2>
      {mayDecide && withoutDraft.length > 1 && (
        <div>
          <Button
            onClick={() => setOpen({ dialog: 'model', ids: withoutDraft.map((it) => it.id) })}
          >
            Let a model write {plural(withoutDraft.length, 'draft', 'drafts')}
          </Button>
        </div>
      )}
      <CardList
        items={urgent}
        cards={cards}
        whenEmpty={
          <EmptyState title={watch.looked_at ? 'Nothing to decide' : 'The app has not looked yet'}>
            {watch.looked_at
              ? `Looked at ${formatDateTime(watch.looked_at)}. It looks once an hour.`
              : 'It looks once an hour while a version is live.'}
          </EmptyState>
        }
      />

      {rules.length > 0 && (
        <Folded summary={`New rules without a test case (${formatNumber(rules.length)})`}>
          <CardList items={rules} cards={cards} />
        </Folded>
      )}
      {wording.length > 0 && (
        <Folded summary={`Only the wording changed (${formatNumber(wording.length)})`}>
          <CardList items={wording} cards={cards} />
        </Folded>
      )}
      {earlier.length > 0 && (
        <Card title="Earlier decisions">
          <DecidedTable
            label="Earlier decisions"
            items={earlier}
            mayDecide={mayDecide}
            onChanged={reload}
          />
        </Card>
      )}

      {open?.dialog === 'apply' && <ApplyDialog count={decided.length} {...dialog} />}
      {open?.dialog === 'blind' && <OpenBlindDialog count={watch.blind_cases} {...dialog} />}
      {open?.dialog === 'model' && (
        <AskModelDialog
          projectId={projectId}
          suggestionIds={open.ids}
          chosen={model}
          onChoose={setModel}
          {...dialog}
        />
      )}
    </div>
  );
}

function LookAgain({ lineId, onDone }: { lineId: string; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>();

  async function look() {
    setBusy(true);
    setProblem(undefined);
    try {
      await unwrap(
        engine.POST('/api/v1/monitoring/lines/{line_id}/test-cases/look', {
          params: { path: { line_id: lineId } },
        }),
      );
      onDone();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button icon="refresh" busy={busy} onClick={look}>
        Look again
      </Button>
      {problem && <ErrorState problem={problem} compact />}
    </>
  );
}

/** What nobody may take for "all is well". */
function Notes({ watch, action }: { watch: CaseWatch; action: ReactNode }) {
  const { problem, not_compared: missing, blind_cases: blind } = watch;
  return (
    <>
      {problem && (
        <Notice tone="bad" title="The last look did not work">
          {problem}
        </Notice>
      )}
      {missing.length > 0 && (
        <Notice
          tone="warn"
          title={`${plural(missing.length, 'changed document is', 'changed documents are')} not compared yet`}
        >
          Their new text was not read or not cut into passages: {missing.join(', ')}. Test cases
          that rest on them may be wrong. Open <Link to="/curation">Curation</Link>.
        </Notice>
      )}
      {blind > 0 && (
        <Notice
          tone="warn"
          title={plural(blind, 'blind test case is affected', 'blind test cases are affected')}
          action={action}
        >
          Which ones stays hidden, so that nobody trains for them. Somebody who may read blind tests
          can open them. They are not blind any more after that.
        </Notice>
      )}
    </>
  );
}

const AT_ONCE = 20;

function CardList(props: {
  items: readonly Suggestion[];
  cards: Omit<Parameters<typeof CaseCard>[0], 'suggestion'>;
  whenEmpty?: ReactNode;
}) {
  const { items, cards, whenEmpty } = props;
  const [shown, setShown] = useState(AT_ONCE);
  if (items.length === 0) return whenEmpty;
  return (
    <>
      {items.slice(0, shown).map((it) => (
        <CaseCard key={it.id} suggestion={it} {...cards} />
      ))}
      {items.length > shown && (
        <div>
          <Button onClick={() => setShown(shown + AT_ONCE)}>
            Show {formatNumber(Math.min(AT_ONCE, items.length - shown))} more of{' '}
            {formatNumber(items.length)}
          </Button>
        </div>
      )}
    </>
  );
}

/** Builds what is inside only when somebody opens it: there can be hundreds. */
function Folded({ summary, children }: { summary: string; children: ReactNode }) {
  const [isOpen, setIsOpen] = useState(false);
  return (
    <details open={isOpen} onToggle={(event) => setIsOpen(event.currentTarget.open)}>
      <summary>{summary}</summary>
      {isOpen && <div className="nx-stack monitoring-folded">{children}</div>}
    </details>
  );
}

function DecidedTable(props: {
  label: string;
  items: readonly Suggestion[];
  mayDecide: boolean;
  onChanged: () => void;
}) {
  const { label, items, mayDecide, onChanged } = props;
  const [busy, setBusy] = useState<string>();
  const [problem, setProblem] = useState<Problem>();

  async function takeBack(id: string) {
    setBusy(id);
    setProblem(undefined);
    try {
      await unwrap(
        engine.POST('/api/v1/monitoring/test-cases/{suggestion_id}/decide-again', {
          params: { path: { suggestion_id: id } },
        }),
      );
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(undefined);
    }
  }

  const columns: Column<Suggestion>[] = [
    {
      id: 'question',
      header: 'Question',
      cell: (it) => it.new_question ?? it.question ?? it.passages[0]?.document_name,
    },
    {
      id: 'decision',
      header: 'Decision',
      cell: (it) => (
        <>
          <StatusLabel tone={it.decision === 'decline' ? 'quiet' : 'info'}>
            {decisionWords(it)}
          </StatusLabel>
          {it.test_set_version && ` in version ${formatNumber(it.test_set_version)}`}
        </>
      ),
    },
    { id: 'answer', header: 'Answer', cell: (it) => it.new_reference ?? it.reference ?? '' },
    {
      id: 'by',
      header: 'By',
      cell: (it) => (
        <>
          {it.decided_by}, {it.decided_at && formatDateTime(it.decided_at)}
          {it.reason && <div className="monitoring-quiet">{it.reason}</div>}
        </>
      ),
    },
  ];
  if (mayDecide) {
    columns.push({
      id: 'back',
      header: 'Change it',
      cell: (it) =>
        it.state !== 'applied' && (
          <Button variant="quiet" busy={busy === it.id} onClick={() => takeBack(it.id)}>
            Decide again
          </Button>
        ),
    });
  }
  return (
    <>
      {problem && <ErrorState problem={problem} compact />}
      <DataTable
        label={label}
        // Long texts wrap, as long as every row can be on the page.
        layout={items.length > 50 ? 'scroll' : 'fit'}
        rows={items}
        columns={columns}
        rowId={(it) => it.id}
      />
    </>
  );
}
