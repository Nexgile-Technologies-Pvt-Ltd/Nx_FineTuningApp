/** What happens to the data of a line on its way into the training (VIS-5, VIS-6). */
import { type Schemas, unwrap } from '@nexgile/api-client';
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
  NumberField,
  parseNumber,
  plural,
  SelectField,
  SidePanel,
  toProblem,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import {
  Chart,
  type CountedUnit,
  largestLoss,
  type LongRows,
  type RowFate,
  type RowStep,
  type RowStepLoss,
  rowLengthsChart,
  rowStepsChart,
} from '@nexgile/ui/charts';
import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import { JobLink } from '../../app/JobTray';
import { useLiveReload } from '../../app/live';
import type { Line } from './words';

type Version = Schemas['DatasetVersionView'];
type Lengths = Schemas['TokenAnswer'];
type Counted = NonNullable<Lengths['count']>;
type Steps = Schemas['RowStepsView'];
type LongRow = Schemas['LongRowView'];
type LostItem = Schemas['LostItemView'];

/** What a training starts with. */
const USUAL_LIMIT = 2048;
const [LOWEST_LIMIT, HIGHEST_LIMIT] = [8, 1_048_576];

const UNITS: Record<CountedUnit, readonly [one: string, many: string]> = {
  document: ['document', 'documents'],
  passage: ['passage', 'passages'],
  row: ['row', 'rows'],
};

const versionName = (version: Pick<Version, 'dataset_name' | 'number' | 'digest'>) =>
  `${version.dataset_name}, version ${version.number}${version.digest === null ? ' (draft)' : ''}`;

/** The choices are in the address, so that a link or a job opens the same picture again. */
function useChoice() {
  const [query, setQuery] = useSearchParams();
  const limit = Number(query.get('limit'));
  return {
    versionId: query.get('version'),
    modelId: query.get('model'),
    limit: limit >= LOWEST_LIMIT && limit <= HIGHEST_LIMIT ? Math.trunc(limit) : USUAL_LIMIT,
    choose: (name: 'version' | 'model' | 'limit', value: string) =>
      setQuery(
        (old) => {
          const next = new URLSearchParams(old);
          next.set(name, value);
          return next;
        },
        { replace: true },
      ),
  };
}

export function LineData({ line }: { line: Line }) {
  const { versionId, choose } = useChoice();
  const versions = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions', {
          params: { query: { line_id: line.id, limit: 200 } },
          signal,
        }),
      ),
    [line.id],
  );
  return (
    <Load state={versions} loadingLabel="Loading the dataset versions">
      {({ items, next_cursor }) => {
        const chosen = items.find((one) => one.id === versionId) ?? items[0] ?? null;
        return (
          <div className="nx-stack">
            {chosen && (
              <Toolbar label="Which data">
                <SelectField
                  className="projects-version"
                  label="Dataset version"
                  hint={next_cursor ? 'The newest 200 are listed.' : undefined}
                  value={chosen.id}
                  onChange={(id) => choose('version', id)}
                  options={items.map((one) => ({ value: one.id, label: versionName(one) }))}
                />
              </Toolbar>
            )}
            <LostData line={line} version={chosen} />
            <Card title="Length of the rows">
              {chosen ? (
                <RowLengths key={chosen.id} line={line} version={chosen} />
              ) : (
                <EmptyState title="No dataset yet">
                  Make a dataset version first. Then this shows which rows are too long for a base
                  model.
                </EmptyState>
              )}
            </Card>
          </div>
        );
      }}
    </Load>
  );
}

// --- Lost rows ---------------------------------------------------------------------------------

interface OpenLoss {
  step: RowStep;
  loss: RowStepLoss | null;
}

function LostData({ line, version }: { line: Line; version: Version | null }) {
  const [open, setOpen] = useState<OpenLoss | null>(null);
  const versionId = version?.id ?? null;
  const steps = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}/row-steps', {
          params: {
            path: { line_id: line.id },
            query: versionId ? { version_id: versionId } : {},
          },
          signal,
        }),
      ),
    [line.id, versionId],
  );
  useLiveReload(['jobs'], steps.reload);
  const chart = useMemo(
    () =>
      rowStepsChart((step, loss) => (
        <LostItems lineId={line.id} versionId={versionId} step={step} loss={loss} />
      )),
    [line.id, versionId],
  );
  const data = useMemo(
    () => ({
      line: line.name,
      dataset: version && versionName(version),
      madeUp: false,
      steps: steps.status === 'ready' ? steps.data.steps : [],
    }),
    [line.name, version, steps],
  );
  const largest = largestLoss(data);

  return (
    <Card title="Lost on the way">
      <Load state={steps} loadingLabel="Counting documents and rows">
        {(found) => (
          <div className="nx-stack">
            {found.steps.length > 0 ? (
              <>
                <Chart chart={chart} data={data} />
                {largest && (
                  <p>
                    <Button onClick={() => setOpen(largest)}>
                      Open the {plural(largest.loss.count, ...UNITS[largest.step.unit])} of the
                      largest loss
                    </Button>
                  </p>
                )}
              </>
            ) : (
              <EmptyState title="Nothing to count yet">
                As soon as documents are read, this shows how many of them end up as approved rows,
                and why the others do not.
              </EmptyState>
            )}
            <Gaps steps={found} />
          </div>
        )}
      </Load>
      <SidePanel
        open={open !== null}
        title={open?.loss ? open.loss.reason : ''}
        onClose={() => setOpen(null)}
      >
        {open && <LostItems lineId={line.id} versionId={versionId} {...open} />}
      </SidePanel>
    </Card>
  );
}

/** What the picture cannot show: parts that did not count, and numbers that do not fit. */
function Gaps({ steps }: { steps: Steps }) {
  const wrong = steps.steps.filter((step) => step.too_many > 0);
  return (
    <>
      {steps.missing.length > 0 && (
        <Notice tone="info" title="Some steps are not in the picture">
          <ul>
            {steps.missing.map((part) => (
              <li key={part.module}>{part.reason}</li>
            ))}
          </ul>
        </Notice>
      )}
      {wrong.map((step) => (
        <Notice
          key={`${step.module}/${step.id}`}
          tone="warn"
          title={`“${step.title}” counted more than the step before it has left`}
        >
          {plural(step.too_many, ...UNITS[step.unit])} too many. Something has changed between the
          two counts, or older data is still in one of them.
        </Notice>
      ))}
    </>
  );
}

const lostColumns: Array<Column<LostItem>> = [
  {
    id: 'name',
    header: 'Name',
    cell: (item) =>
      item.screen_path ? (
        <Link to={item.screen_path}>
          <bdi>{item.name}</bdi>
        </Link>
      ) : (
        <bdi>{item.name}</bdi>
      ),
    minWidth: 12,
    grow: 2,
  },
  {
    id: 'reasons',
    header: 'Why',
    cell: (item) => item.reasons.join('. Also: '),
    minWidth: 14,
    grow: 3,
  },
];

function LostItems(props: {
  lineId: string;
  versionId: string | null;
  step: RowStep & { screen_path?: string | null };
  loss: RowStepLoss | null;
}) {
  const { lineId, versionId, step, loss } = props;
  const screen = step.screen_path && <Link to={step.screen_path}>Open “{step.title}”</Link>;
  if (!loss || loss.is_waiting) {
    const count = plural(loss?.count ?? step.left, ...UNITS[step.unit]);
    return (
      <div className="nx-stack">
        <p>
          {loss
            ? `${count} came out of the step before, and “${step.title}” has not looked at them yet.`
            : `${count} went on after “${step.title}”.`}
        </p>
        {screen && <p>{screen}</p>}
      </div>
    );
  }
  return <LossTable lineId={lineId} versionId={versionId} step={step} loss={loss} />;
}

function LossTable(props: {
  lineId: string;
  versionId: string | null;
  step: RowStep;
  loss: RowStepLoss;
}) {
  const { lineId, versionId, step, loss } = props;
  const rows = useCursorRows<LostItem>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}/row-steps/items', {
          params: {
            path: { line_id: lineId },
            query: {
              module: step.module,
              step_id: step.id,
              loss_id: loss.id,
              limit,
              ...(versionId ? { version_id: versionId } : {}),
              ...(cursor ? { cursor } : {}),
            },
          },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [lineId, versionId, step.module, step.id, loss.id],
    100,
  );
  return (
    <DataTable
      label={`Lost at “${step.title}”: ${loss.reason}`}
      columns={lostColumns}
      rows={rows}
      rowId={(item) => item.id}
      whenEmpty={<EmptyState title="These items are gone">They were deleted since.</EmptyState>}
    />
  );
}

// --- Long rows ---------------------------------------------------------------------------------

function RowLengths({ line, version }: { line: Line; version: Version }) {
  const { modelId, limit, choose } = useChoice();
  const models = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models', {
          params: { query: { project_id: line.project_id, use: ['chat'] } },
          signal,
        }),
      ),
    [line.project_id],
  );
  return (
    <div className="nx-stack">
      <Toolbar label="How the rows are read">
        <SelectField
          label="Base model"
          placeholder={models.status === 'loading' ? 'Loading models' : 'Choose a model'}
          value={modelId ?? ''}
          onChange={(id) => choose('model', id)}
          options={(models.status === 'ready' ? models.data.items : []).map((one) => ({
            value: one.id,
            label: one.sample_data ? `${one.name} (sample data)` : one.name,
          }))}
        />
        <LimitField limit={limit} onChange={(next) => choose('limit', String(next))} />
      </Toolbar>
      {models.status === 'error' && (
        <ErrorState problem={models.problem} onRetry={models.reload} compact />
      )}
      {modelId ? (
        <ForModel
          key={modelId}
          version={version}
          modelId={modelId}
          limit={limit}
          onLimit={(next) => choose('limit', String(next))}
        />
      ) : (
        <EmptyState title="Choose a base model">
          Each model cuts text into tokens in its own way, so the count needs the model that you
          want to train.
        </EmptyState>
      )}
    </div>
  );
}

/** Waits until the typing has stopped, and takes only numbers that a training takes too. */
function LimitField({ limit, onChange }: { limit: number; onChange: (limit: number) => void }) {
  const [text, setText] = useState(String(limit));
  const wanted = parseNumber(text);
  const isRight =
    wanted !== null &&
    Number.isInteger(wanted) &&
    wanted >= LOWEST_LIMIT &&
    wanted <= HIGHEST_LIMIT;
  useEffect(() => setText(String(limit)), [limit]);
  useEffect(() => {
    if (!isRight || wanted === limit) return undefined;
    const timer = setTimeout(() => onChange(wanted), 400);
    return () => clearTimeout(timer);
  });
  return (
    <NumberField
      label="Length limit"
      unit="tokens"
      value={text}
      onChange={setText}
      error={
        isRight
          ? null
          : `Enter a whole number from ${LOWEST_LIMIT} to ${formatNumber(HIGHEST_LIMIT)}.`
      }
    />
  );
}

function ForModel(props: {
  version: Version;
  modelId: string;
  limit: number;
  onLimit: (limit: number) => void;
}) {
  const { version, modelId, limit, onLimit } = props;
  const [problem, setProblem] = useState<ReturnType<typeof toProblem> | null>(null);
  const answer = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/token-lengths', {
          params: { query: { version_id: version.id, model_id: modelId, limit_tokens: limit } },
          signal,
        }),
      ),
    [version.id, modelId],
  );
  const { reload } = answer;
  const known = answer.status === 'ready' ? answer.data : null;
  const shownLimit = known?.count?.limit;
  useEffect(() => {
    // Another limit is asked for without taking the picture away.
    if (shownLimit !== undefined && shownLimit !== limit) reload();
  }, [shownLimit, limit, reload]);
  useLiveReload(['jobs'], reload);

  const count = useCallback(async () => {
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/projects/token-lengths', {
          body: { version_id: version.id, model_id: modelId },
        }),
      );
      reload();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }, [version.id, modelId, reload]);

  // Nothing has counted yet: start, so that choosing a model is enough. Asking twice is harmless.
  const isNew = known && !known.count && !known.job_id && !known.missing && !known.failed;
  useEffect(() => {
    if (isNew) void count();
  }, [isNew, count]);

  return (
    <Load state={answer} loadingLabel="Loading the lengths">
      {(found) => (
        <div className="nx-stack">
          <Progress answer={found} modelId={modelId} onCount={() => void count()} />
          {problem && <ErrorState problem={problem} onRetry={() => void count()} compact />}
          {found.count && (
            <Picture answer={found} count={found.count} modelId={modelId} onLimit={onLimit} />
          )}
        </div>
      )}
    </Load>
  );
}

function Progress(props: { answer: Lengths; modelId: string; onCount: () => void }) {
  const { answer, modelId, onCount } = props;
  const again = (
    <Button size="small" icon="refresh" onClick={onCount}>
      Count again
    </Button>
  );
  if (answer.job_id) {
    return (
      <Notice
        tone="info"
        title="Counting tokens"
        action={<JobLink id={answer.job_id}>Show the job</JobLink>}
      >
        {answer.count
          ? 'You see the count from before until this one is done.'
          : 'The picture appears here when it is done. You can go on working.'}
      </Notice>
    );
  }
  if (answer.missing) {
    return (
      <Notice
        tone="warn"
        title={`The files of ${answer.model.name} are not on this computer`}
        action={
          <Link to={`/catalogue/models/${encodeURIComponent(modelId)}`}>Download the model</Link>
        }
      >
        {answer.missing.detail} {answer.missing.next_step} The count needs the model’s own
        tokenizer.
      </Notice>
    );
  }
  if (answer.failed) {
    return (
      <Notice tone="bad" title="The tokens were not counted" action={again}>
        {answer.failed.detail} {answer.failed.next_step}
      </Notice>
    );
  }
  if (answer.count && !answer.count.is_current) {
    return (
      <Notice tone="warn" title="The rows have changed since they were counted" action={again}>
        This is the count of {formatDateTime(answer.count.counted_at)}.
      </Notice>
    );
  }
  return null;
}

function Picture(props: {
  answer: Lengths;
  count: Counted;
  modelId: string;
  onLimit: (limit: number) => void;
}) {
  const { answer, count, modelId, onLimit } = props;
  const { version, model } = answer;
  const [open, setOpen] = useState<LongRows | null>(null);
  const chart = useMemo(
    () =>
      rowLengthsChart((wanted) => <LongRowTable {...{ modelId, wanted }} versionId={version.id} />),
    [version.id, modelId],
  );
  const data = useMemo(
    () => ({
      ...count,
      dataset: `${version.name}, version ${version.number}${version.is_draft ? ' (draft)' : ''}`,
      model: model.name,
      contextLength: model.context_length,
      madeUp: version.is_sample_data,
    }),
    [count, version, model],
  );
  const openRows = (fate: RowFate, words: ReactNode) =>
    count.rows[fate] > 0 && (
      <Button onClick={() => setOpen({ fate, limit: count.limit })}>{words}</Button>
    );
  const canRaise =
    count.longest > count.limit &&
    (model.context_length === null || count.longest <= model.context_length);

  if (count.rows.whole + count.rows.answer_cut + count.rows.no_answer === 0) {
    return (
      <>
        <EmptyState title="No rows to count">
          This dataset version has no rows for a training yet.
        </EmptyState>
        <RefusedRows count={count} />
      </>
    );
  }
  return (
    <>
      <Chart chart={chart} data={data} />
      <div className="nx-row">
        {openRows(
          'answer_cut',
          `Open the ${plural(count.rows.answer_cut, 'row', 'rows')} with a cut answer`,
        )}
        {openRows(
          'no_answer',
          `Open the ${plural(count.rows.no_answer, 'row', 'rows')} without any answer`,
        )}
        {canRaise && (
          <Button onClick={() => onLimit(count.longest)}>
            Try a limit of {formatNumber(count.longest)}
          </Button>
        )}
      </div>
      <p className="nx-hint">
        The limit here only shows what would happen. A training run has a limit of its own, which
        you set when you start it. The training cuts a long row at its end.
        {!count.is_exact && ' This tokenizer may count up to 1% fewer tokens in the training.'}
      </p>
      <RefusedRows count={count} />
      <SidePanel
        open={open !== null}
        title={open?.fate === 'no_answer' ? 'Rows without any answer' : 'Rows with a cut answer'}
        onClose={() => setOpen(null)}
      >
        {open && <LongRowTable versionId={version.id} modelId={modelId} wanted={open} />}
      </SidePanel>
    </>
  );
}

function RefusedRows({ count }: { count: Counted }) {
  if (count.refused.length === 0) return null;
  return (
    <Notice tone="warn" title="The training would leave out more rows">
      <ul>
        {count.refused.map(({ reason, rows }) => (
          <li key={reason}>
            {plural(rows, 'row', 'rows')}: {reason}
          </li>
        ))}
      </ul>
    </Notice>
  );
}

const longColumns: Array<Column<LongRow>> = [
  {
    id: 'row',
    header: 'Row',
    cell: (row) => <Link to={row.screen_path}>Row {formatNumber(row.position + 1)}</Link>,
    minWidth: 7,
  },
  {
    id: 'tokens',
    header: 'Tokens',
    cell: (row) => formatNumber(row.tokens),
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'answer',
    header: 'Answer starts at',
    cell: (row) => formatNumber(row.answer_starts),
    align: 'end',
    minWidth: 8,
  },
];

function LongRowTable(props: { versionId: string; modelId: string; wanted: LongRows }) {
  const { versionId, modelId, wanted } = props;
  const { fate, limit: limitTokens, atLeast, atMost } = wanted;
  const rows = useCursorRows<LongRow>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/projects/token-lengths/rows', {
          params: {
            query: {
              version_id: versionId,
              model_id: modelId,
              fate,
              limit_tokens: limitTokens,
              limit,
              ...(atLeast === undefined ? {} : { at_least: atLeast }),
              ...(atMost === undefined ? {} : { at_most: atMost }),
              ...(cursor ? { cursor } : {}),
            },
          },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [versionId, modelId, fate, limitTokens, atLeast, atMost],
    100,
  );
  return (
    <DataTable
      label="Rows, the longest first"
      columns={longColumns}
      rows={rows}
      rowId={(row) => row.row_id}
      whenEmpty={<EmptyState title="These rows are gone">Count again to refresh.</EmptyState>}
    />
  );
}
