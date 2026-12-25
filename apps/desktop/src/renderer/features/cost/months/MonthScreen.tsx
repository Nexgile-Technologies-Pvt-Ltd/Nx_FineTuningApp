/** One month for finance: its files, the proof that they add up, and why each line counts. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  StatusLabel,
  Tabs,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { saveFile } from '../../../app/save-file';
import { inAll } from '../text';
import { Charges } from './Charges';
import { LateCosts } from './LateCosts';
import {
  fileName,
  type LineCount,
  type MonthDetails,
  monthSum,
  type Only,
  RUN_KINDS,
} from './words';

type View = 'charges' | 'lines' | 'runs' | 'late';

export function MonthScreen({ params }: ScreenProps) {
  const month = params.month ?? '';
  const details = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/cost/months/{month}', { params: { path: { month } }, signal })),
    [month],
  );
  return (
    <Load state={details} loadingLabel="Adding up the month">
      {(loaded) => (
        <Month
          month={month}
          details={loaded}
          onClosed={() => {
            if (details.status !== 'loading') details.reload();
          }}
        />
      )}
    </Load>
  );
}

function Month(props: { month: string; details: MonthDetails; onClosed: () => void }) {
  const { month, details, onClosed } = props;
  const { report, label } = details;
  const { summary } = report;
  const [view, setView] = useState<View>('charges');
  const [only, setOnly] = useState<Only>({});
  const [asking, setAsking] = useState(false);
  const closed = report.closed_at !== null;
  const hasFilter = Object.keys(only).length > 0;

  const saveCosts = () =>
    unwrap(
      engine.GET('/api/v1/cost/months/{month}/costs.csv', {
        params: { path: { month }, query: only },
        parseAs: 'text',
      }),
    );
  const saveLines = () =>
    unwrap(
      engine.GET('/api/v1/cost/months/{month}/lines.csv', {
        params: { path: { month } },
        parseAs: 'text',
      }),
    );
  const close = async () => {
    await unwrap(engine.POST('/api/v1/cost/months/{month}/close', { params: { path: { month } } }));
    announce(`${label} is closed.`);
    onClosed();
  };
  const refusal = details.cannot_close;
  return (
    <div className="nx-stack">
      <PageHeader
        title={label}
        trail={<Link to="/cost?view=months">Costs</Link>}
        actions={
          !closed && (
            <Button
              variant="primary"
              onClick={() => setAsking(true)}
              {...(refusal && { blockedReason: `${refusal.detail} ${refusal.next_step}` })}
            >
              {`Close ${label}`}
            </Button>
          )
        }
      >
        {closed ? (
          <>
            <StatusLabel tone="good">Closed</StatusLabel> on {formatDateTime(report.closed_at)}. Its
            files never change again.
          </>
        ) : (
          <>
            <StatusLabel tone="quiet">Open</StatusLabel> Its files can still change until it is
            closed.
          </>
        )}
      </PageHeader>
      {summary.open_entries > 0 && (
        <Notice
          tone="warn"
          title={`${plural(summary.open_entries, 'cost has', 'costs have')} no price yet and ${summary.open_entries === 1 ? 'is' : 'are'} not in the sum.`}
        >
          {closed
            ? 'When a price is added, its amount goes into the next open month.'
            : 'Add the missing price in the price book before you close the month. After that, the amount goes into the next month.'}
        </Notice>
      )}
      <Card title={inAll(summary, monthSum(summary))}>
        <div className="nx-stack">
          <p>
            {plural(summary.entries, 'cost', 'costs')} and{' '}
            {plural(summary.corrections, 'correction', 'corrections')}.{' '}
            {counted(summary.counted_lines, summary.counted_retrains, summary.counted_experiments)}
          </p>
          <div className="nx-row">
            <SaveButton name={fileName('Costs', month, closed, only)} load={saveCosts}>
              {hasFilter ? 'Save the costs you chose (CSV)' : 'Save the costs (CSV)'}
            </SaveButton>
            <SaveButton name={fileName('What counts', month, closed)} load={saveLines}>
              Save what counts (CSV)
            </SaveButton>
          </div>
        </div>
      </Card>
      <Comparison details={details} />
      <Tabs<View>
        label="Parts of the month"
        active={view}
        onChange={setView}
        tabs={[
          { id: 'charges', label: 'Costs in the file' },
          { id: 'lines', label: 'Model lines' },
          { id: 'runs', label: 'Training runs' },
          { id: 'late', label: 'From earlier months' },
        ]}
      >
        {view === 'charges' && <Charges charges={report.charges} only={only} onOnly={setOnly} />}
        {view === 'lines' && <Lines details={details} />}
        {view === 'runs' && <Runs details={details} />}
        {view === 'late' && <LateCosts month={month} />}
      </Tabs>
      <ConfirmDialog
        open={asking}
        title={`Close ${label} for good?`}
        confirmLabel={`Close ${label}`}
        onConfirm={close}
        onClose={() => setAsking(false)}
      >
        <p>
          Its files, the codes and the count of model lines become final. There is no way back. A
          cost or correction that comes later goes into the next month, with the name of this one.
        </p>
        {summary.open_entries > 0 && (
          <p>{`${plural(summary.open_entries, 'cost still has', 'costs still have')} no price.`}</p>
        )}
      </ConfirmDialog>
    </div>
  );
}

function counted(lines: number, retrains: number, experiments: number): string {
  const extra = [
    retrains > 0 && plural(retrains, 'retrain', 'retrains'),
    experiments > 0 && plural(experiments, 'experiment', 'experiments'),
  ].filter(Boolean);
  const all = [plural(lines, 'model line', 'model lines'), ...extra].join(' and ');
  return `${all} ${lines === 1 && extra.length === 0 ? 'counts' : 'count'} towards the price of the app.`;
}

function SaveButton(props: { name: string; load: () => Promise<unknown>; children: string }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const save = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const file = new Blob([String(await props.load())], { type: 'text/csv' });
      const saved = await saveFile(props.name, file);
      announce(saved ? `Saved ${props.name}.` : 'Nothing was saved.');
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Button icon="download" busy={busy} onClick={() => void save()}>
        {props.children}
      </Button>
      {problem && <ErrorState problem={problem} compact />}
    </>
  );
}

/** The file and the ledger, added up one apart from the other, with all digits. */
function Comparison({ details }: { details: MonthDetails }) {
  const { comparison, label } = details;
  if (comparison.length === 0) return null;
  const isEqual = comparison.every((it) => it.is_equal);
  return (
    <Card title="Does the file add up to the ledger?">
      <div className="nx-stack">
        {isEqual ? (
          <p>
            <StatusLabel tone="good">Yes, to the last digit</StatusLabel>
          </p>
        ) : (
          <Notice tone="bad" title="No. The file and the ledger differ.">
            Do not send this file. Report it as a bug, with the numbers below.
          </Notice>
        )}
        {comparison.map((it) => (
          <KeyValueList
            key={it.currency}
            items={[
              { label: `Ledger for ${label}`, value: `${it.ledger} ${it.currency}` },
              ...(Number(it.added_late) === 0
                ? []
                : [
                    {
                      label: 'Added: from earlier months that were closed',
                      value: `${it.added_late} ${it.currency}`,
                    },
                  ]),
              ...(Number(it.moved_on) === 0
                ? []
                : [
                    {
                      label: 'Taken off: came after this month was closed, and is in a later file',
                      value: `${it.moved_on} ${it.currency}`,
                    },
                  ]),
              { label: 'File', value: `${it.file} ${it.currency}` },
            ]}
          />
        ))}
      </div>
    </Card>
  );
}

function Counts({ counts }: { counts: boolean }) {
  return counts ? (
    <StatusLabel tone="good">Counts</StatusLabel>
  ) : (
    <StatusLabel tone="quiet">Does not count</StatusLabel>
  );
}

function Lines({ details }: { details: MonthDetails }) {
  const { lines, rule_text: rule, live_times_known: known } = details.report;
  const [counting, others] = [lines.filter((it) => it.counts), lines.filter((it) => !it.counts)];
  return (
    <div className="nx-stack">
      <p>{rule}</p>
      {!known && (
        <Notice tone="warn" title="The model registry is off in this version of the app.">
          It says when a model line goes live. While it is off, no new model line can count.
        </Notice>
      )}
      {lines.length === 0 ? (
        <EmptyState title="No model lines in this month">
          A model line is listed here from the month in which it was made.
        </EmptyState>
      ) : (
        <Reasons
          items={[...counting, ...others]}
          keyOf={(it) => it.line.id}
          heading={lineHeading}
          counts={(it) => it.counts}
          reason={(it) => it.reason}
        />
      )}
    </div>
  );
}

const lineHeading = (it: LineCount): string => `${it.line.label}, in ${it.project.label}`;

function Runs({ details }: { details: MonthDetails }) {
  const { runs } = details.report;
  if (runs.length === 0) {
    return (
      <EmptyState title="No training runs in this month">
        A run is listed in the month of its first cost, also when it ran for free on this computer.
      </EmptyState>
    );
  }
  return (
    <Reasons
      items={runs}
      keyOf={(it) => it.job_id}
      heading={(it) =>
        `${RUN_KINDS[it.kind]}${it.version ? ` ${it.version}` : ''} of ${it.line?.label ?? 'no model line'}, ${formatDateTime(it.first_cost_at)}`
      }
      counts={(it) => it.counts}
      reason={(it) => it.reason}
    />
  );
}

const AT_ONCE = 100;

/** Each item with its answer and the whole reason. Nothing is cut off. */
function Reasons<Item>(props: {
  items: Item[];
  keyOf: (item: Item) => string;
  heading: (item: Item) => string;
  counts: (item: Item) => boolean;
  reason: (item: Item) => string;
}) {
  const [shown, setShown] = useState(AT_ONCE);
  const rest = props.items.length - shown;
  return (
    <div className="nx-stack">
      <ul className="nx-stack" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {props.items.slice(0, shown).map((item) => (
          <li key={props.keyOf(item)}>
            <strong dir="auto">{props.heading(item)}</strong> <Counts counts={props.counts(item)} />
            <br />
            {props.reason(item)}
          </li>
        ))}
      </ul>
      {rest > 0 && (
        <div className="nx-row">
          <Button onClick={() => setShown(shown + AT_ONCE)}>
            {`Show ${Math.min(rest, AT_ONCE)} more of ${rest}`}
          </Button>
        </div>
      )}
    </div>
  );
}
