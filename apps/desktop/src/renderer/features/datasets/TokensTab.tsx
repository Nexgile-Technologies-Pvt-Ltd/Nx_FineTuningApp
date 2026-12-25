/** What a model sees of the rows: every token, where a row is cut, and which tokens count in the training. */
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
  formatShare,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  Progress,
  SelectField,
  SidePanel,
  StatusLabel,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { engine } from '../../app/engine';
import {
  page,
  type Row,
  type TokenCount,
  type TokenPreview,
  type TokenSide,
  type TokenTotals,
  useAction,
  type Version,
} from './api';
import { question, SIDE } from './labels';

/** The limits that a training takes. */
const LOWEST = 8;
const HIGHEST = 1_048_576;
const USUAL = 2048;
const AT_ONCE = 2000;
const POLL_MS = 1000;

const FORM: Record<TokenTotals['form'], string> = {
  conversation: 'Conversations',
  pair: 'Pairs of a better and a worse answer',
  text: 'Plain texts',
};

const SIDE_NAME: Record<TokenSide['name'], string> = {
  conversation: 'The conversation',
  chosen: 'The better answer',
  rejected: 'The worse answer',
  text: 'The text',
};

interface Reading {
  versionId: string;
  modelId: string;
  maxLength: number;
}

// --- One row ----------------------------------------------------------------------------------

type Tokens = TokenSide['tokens'];

interface Stretch {
  start: number;
  end: number;
  /** The number of the part, from 1 on, or null when these tokens do not count. */
  part: number | null;
  isCut: boolean;
}

/** Neighbours that share the same fate. A cut always begins a new stretch. */
export function stretches(side: TokenSide, cutAt: number | null): Stretch[] {
  const borders = new Set([0, side.count]);
  for (const { start, end } of side.parts) borders.add(start).add(end);
  if (cutAt !== null && cutAt < side.count) borders.add(cutAt);
  const places = [...borders].sort((one, other) => one - other);
  return places.slice(0, -1).map((start, at) => {
    const part = side.parts.findIndex((it) => it.start <= start && start < it.end);
    return {
      start,
      end: places[at + 1] ?? side.count,
      part: part < 0 ? null : part + 1,
      isCut: cutAt !== null && start >= cutAt,
    };
  });
}

function heading(stretch: Stretch, parts: number) {
  const size = plural(stretch.end - stretch.start, 'token', 'tokens');
  if (stretch.isCut) return <StatusLabel tone="bad">{`Cut away: ${size}`}</StatusLabel>;
  if (stretch.part === null) {
    return <StatusLabel tone="quiet">{`Read, does not count: ${size}`}</StatusLabel>;
  }
  const which = parts > 1 ? `, part ${stretch.part} of ${parts}` : '';
  return <StatusLabel tone="good">{`Counts${which}: ${size}`}</StatusLabel>;
}

function Words({ tokens, first }: { tokens: Tokens; first: number }) {
  return (
    <p className="ds-tokens" dir="auto">
      {tokens.map((token, at) =>
        token.text === '' ? null : (
          // The order never changes, so the position names a token.
          <span
            key={first + at}
            className={token.mark ? 'ds-token ds-token-mark' : 'ds-token'}
            title={`Token ${formatNumber(first + at + 1)}${token.mark ? ', a mark of the model' : ''}`}
          >
            {token.text.replaceAll('\n', '↵\n')}
          </span>
        ),
      )}
    </p>
  );
}

function SideOfRow(props: { side: TokenSide; cutAt: number | null; path: Reading; rowId: string }) {
  const { side, cutAt, path, rowId } = props;
  const [tokens, setTokens] = useState(side.tokens);
  const action = useAction();
  const more = () =>
    void action.run(async () => {
      const next = await unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/rows/{row_id}/tokens', {
          params: {
            path: { version_id: path.versionId, row_id: rowId },
            query: {
              model_id: path.modelId,
              max_length: path.maxLength,
              skip: tokens.length,
              limit: AT_ONCE,
            },
          },
        }),
      );
      const found = next.sides.find((it) => it.name === side.name)?.tokens ?? [];
      setTokens((old) => [...old, ...found]);
    });
  return (
    <Card title={SIDE_NAME[side.name]}>
      <div className="nx-stack">
        <p>
          {plural(side.count, 'token', 'tokens')}, and {formatNumber(side.counted)} of them count.
        </p>
        {stretches(side, cutAt)
          .filter((it) => it.start < tokens.length)
          .map((it) => (
            <section
              key={it.start}
              className={it.isCut ? 'ds-stretch ds-stretch-cut' : 'ds-stretch'}
            >
              {heading(it, side.parts.length)}
              <Words tokens={tokens.slice(it.start, it.end)} first={it.start} />
            </section>
          ))}
        {action.problem && <ErrorState problem={action.problem} compact />}
        {tokens.length < side.count && (
          <div className="nx-row">
            <span>
              {formatNumber(tokens.length)} of {formatNumber(side.count)} tokens are shown.
            </span>
            <Button size="small" busy={action.busy} onClick={more}>
              Show more tokens
            </Button>
          </div>
        )}
      </div>
    </Card>
  );
}

function Findings({ preview }: { preview: TokenPreview }) {
  const { findings, max_length, fate } = preview;
  return (
    <>
      {findings.includes('nothing_counts') && (
        <Notice tone="bad" title="Nothing in this row counts, so the training leaves it out">
          <span dir="auto">{preview.reason}</span>
        </Notice>
      )}
      {fate === 'cut' && (
        <Notice tone="warn" title={`The end is cut after ${formatNumber(max_length)} tokens`}>
          The model learns an answer that stops too early. Shorten the row, or train with a higher
          length limit.
        </Notice>
      )}
      {fate === 'pieces' && (
        <Notice tone="info" title="This text becomes several rows">
          Each of them has at most {formatNumber(max_length)} tokens, and nothing is lost.
        </Notice>
      )}
      {findings.includes('mark_twice') && (
        <Notice tone="warn" title="A start or end mark stands twice in a row">
          <code>{preview.marks_twice.join(', ')}</code> Look for the mark in the text of the row and
          remove it there. The chat template writes it already.
        </Notice>
      )}
      {findings.includes('answers_skipped') && (
        <Notice tone="warn" title="Only the last answer counts">
          The chat template of this model writes earlier answers in another way, so the training
          cannot find them again.
        </Notice>
      )}
      {preview.added_by_template && (
        <Notice tone="info" title="The chat template adds this by itself">
          <span dir="auto">{preview.added_by_template}</span>
        </Notice>
      )}
      {!preview.exact && (
        <Notice tone="info" title="The training can mark a few tokens more or less">
          {preview.why_not_exact} The app found the answers by comparing texts instead.
        </Notice>
      )}
    </>
  );
}

function RowAsTokens({ reading, rowId }: { reading: Reading; rowId: string }) {
  const { versionId, modelId, maxLength } = reading;
  const preview = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/rows/{row_id}/tokens', {
          params: {
            path: { version_id: versionId, row_id: rowId },
            query: { model_id: modelId, max_length: maxLength, limit: AT_ONCE },
          },
          signal,
        }),
      ),
    [versionId, rowId, modelId, maxLength],
  );
  return (
    <Load state={preview} loadingLabel="Cutting the row into tokens">
      {(found) => (
        <div className="nx-stack">
          <Findings preview={found} />
          {found.sides.map((side) => (
            <SideOfRow
              key={side.name}
              side={side}
              cutAt={found.form === 'text' ? null : found.max_length}
              path={reading}
              rowId={rowId}
            />
          ))}
        </div>
      )}
    </Load>
  );
}

// --- The whole version ---------------------------------------------------------------------------

function RowLinks(props: { ids: string[]; count: number; onOpen: (rowId: string) => void }) {
  const { ids, count, onOpen } = props;
  return (
    <div className="nx-row">
      {ids.map((id, at) => (
        <Button key={id} size="small" onClick={() => onOpen(id)}>
          Open row {formatNumber(at + 1)}
        </Button>
      ))}
      {count > ids.length && <span>and {formatNumber(count - ids.length)} more</span>}
    </div>
  );
}

function Dropped({ totals, onOpen }: { totals: TokenTotals; onOpen: (rowId: string) => void }) {
  const reasons = new Map<string, string[]>();
  for (const { row_id, reason } of totals.dropped) {
    reasons.set(reason, [...(reasons.get(reason) ?? []), row_id]);
  }
  return (
    <Notice
      tone="bad"
      title={`${plural(totals.dropped_rows, 'row has', 'rows have')} nothing that counts`}
    >
      <div className="nx-stack">
        <p>The training leaves them out.</p>
        {[...reasons].map(([reason, rows]) => (
          <div key={reason}>
            <p dir="auto">{reason}</p>
            <RowLinks ids={rows} count={rows.length} onOpen={onOpen} />
          </div>
        ))}
        {totals.dropped_rows > totals.dropped.length && (
          <p>Only the first {formatNumber(totals.dropped.length)} are listed.</p>
        )}
      </div>
    </Notice>
  );
}

function OneForm({ totals, onOpen }: { totals: TokenTotals; onOpen: (rowId: string) => void }) {
  const rows = totals.train_rows + totals.validation_rows;
  return (
    <section className="nx-stack ds-run">
      <h3>{FORM[totals.form]}</h3>
      <KeyValueList
        items={[
          { label: 'Rows to train with', value: formatNumber(totals.train_rows) },
          { label: 'Rows to validate with', value: formatNumber(totals.validation_rows) },
          { label: 'Tokens', value: formatNumber(totals.total_tokens) },
          {
            label: 'Tokens that count',
            value:
              totals.total_tokens > 0
                ? `${formatNumber(totals.answer_tokens)} (${formatShare(totals.answer_tokens / totals.total_tokens)})`
                : '0',
          },
          { label: 'Longest row', value: plural(totals.longest_tokens, 'token', 'tokens') },
          totals.form === 'text'
            ? { label: 'Texts in several rows', value: formatNumber(totals.split_rows) }
            : {
                label: 'Rows that are cut',
                value:
                  totals.cut_rows > 0 ? (
                    <StatusLabel tone="warn">
                      {`${formatNumber(totals.cut_rows)} of ${formatNumber(rows)}`}
                    </StatusLabel>
                  ) : (
                    'None'
                  ),
              },
        ]}
      />
      {totals.dropped_rows > 0 && <Dropped totals={totals} onOpen={onOpen} />}
      {totals.marks_twice > 0 && (
        <Notice
          tone="warn"
          title={`In ${plural(totals.marks_twice, 'row', 'rows')}, a start or end mark stands twice in a row`}
        >
          <RowLinks ids={totals.twice} count={totals.marks_twice} onOpen={onOpen} />
        </Notice>
      )}
      {totals.only_last_answer > 0 && (
        <Notice
          tone="warn"
          title={`In ${plural(totals.only_last_answer, 'conversation', 'conversations')}, only the last answer counts`}
        >
          The chat template of this model writes earlier answers in another way.
        </Notice>
      )}
    </section>
  );
}

const isActive = (count: TokenCount) => count.state === 'queued' || count.state === 'running';

function Totals(props: {
  reading: Reading;
  whyNotNow: string | null;
  onOpen: (rowId: string) => void;
}) {
  const { reading, whyNotNow, onOpen } = props;
  const { versionId, modelId, maxLength } = reading;
  const path = { version_id: versionId };
  const count = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/tokens', {
          params: { path, query: { model_id: modelId, max_length: maxLength } },
          signal,
        }),
      ),
    [versionId, modelId, maxLength],
  );
  const action = useAction();
  const waits = count.status === 'ready' && isActive(count.data);
  const { reload } = count;
  useEffect(() => {
    if (!waits) return undefined;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [waits, reload]);
  const start = () =>
    void action.run(async () => {
      await unwrap(
        engine.POST('/api/v1/datasets/versions/{version_id}/tokens', {
          params: { path },
          body: { model_id: modelId, max_length: maxLength },
        }),
      );
      reload();
    });
  const button = (label: string) => (
    <Button variant="primary" busy={action.busy} blockedReason={whyNotNow} onClick={start}>
      {label}
    </Button>
  );
  return (
    <Card title="All rows together">
      <div className="nx-stack">
        {action.problem && <ErrorState problem={action.problem} compact />}
        <Load state={count} loadingLabel="Loading the totals">
          {(found) => {
            if (found.job_id === null) {
              return (
                <EmptyState title="Nobody has counted yet" action={button('Count all rows')}>
                  The app prepares {plural(found.rows, 'row', 'rows')} as a training does, and shows
                  the numbers that its log will show.
                </EmptyState>
              );
            }
            if (isActive(found)) {
              return (
                <Progress
                  label="Counting"
                  value={found.percent === null ? null : found.percent / 100}
                  detail={plural(found.rows, 'row', 'rows')}
                />
              );
            }
            if (found.state !== 'succeeded') {
              return (
                <Notice tone="bad" title="The count has stopped" action={button('Count again')}>
                  {[found.detail, found.next_step].filter(Boolean).join(' ')}
                </Notice>
              );
            }
            return (
              <>
                {!found.is_current && (
                  <Notice
                    tone="warn"
                    title="These numbers are out of date"
                    action={button('Count again')}
                  >
                    The rows or the model have changed since.
                  </Notice>
                )}
                {found.totals.length === 0 && (
                  <p>This version has no rows to train or to validate with.</p>
                )}
                {found.totals.map((it) => (
                  <OneForm key={it.form} totals={it} onOpen={onOpen} />
                ))}
                {found.counted_at && <p>Counted {formatDateTime(found.counted_at)}.</p>}
              </>
            );
          }}
        </Load>
      </div>
    </Card>
  );
}

const columns: ReadonlyArray<Column<Row>> = [
  { id: 'question', header: 'Question', cell: (row) => question(row) || 'Plain text' },
  { id: 'split', header: 'Used for', cell: (row) => SIDE[row.split] },
];

function ForModel({ reading, whyNotNow }: { reading: Reading; whyNotNow: string | null }) {
  const [open, setOpen] = useState<string | null>(null);
  const { versionId } = reading;
  const rows = useCursorRows<Row>(
    ({ cursor, limit, signal }) =>
      page(
        engine.GET('/api/v1/datasets/versions/{version_id}/rows', {
          params: { path: { version_id: versionId }, query: { cursor, limit } },
          signal,
        }),
      ),
    [versionId],
  );
  return (
    <>
      <Totals reading={reading} whyNotNow={whyNotNow} onOpen={setOpen} />
      <DataTable
        label="Rows to look at"
        columns={columns}
        rows={rows}
        rowId={(row) => row.row_id}
        onOpenRow={(row) => setOpen(row.row_id)}
        whenEmpty={<EmptyState title="No rows yet" />}
      />
      <SidePanel
        open={open !== null}
        title="The row as the model sees it"
        onClose={() => setOpen(null)}
      >
        {open && <RowAsTokens reading={reading} rowId={open} />}
      </SidePanel>
    </>
  );
}

export function TokensTab({ version }: { version: Version }) {
  const [modelId, setModelId] = useState('');
  const [text, setText] = useState(String(USUAL));
  const [maxLength, setMaxLength] = useState(USUAL);
  const wanted = parseNumber(text);
  const isRight =
    wanted !== null && Number.isInteger(wanted) && wanted >= LOWEST && wanted <= HIGHEST;
  useEffect(() => {
    if (!isRight || wanted === null || wanted === maxLength) return undefined;
    // Only once the typing has stopped.
    const timer = setTimeout(() => setMaxLength(wanted), 400);
    return () => clearTimeout(timer);
  }, [isRight, wanted, maxLength]);
  // Until then a count would use the limit from before.
  let whyNotNow: string | null = null;
  if (!isRight) whyNotNow = 'The length limit is not a number that a training takes.';
  else if (wanted !== maxLength) whyNotNow = 'The page takes over the new length limit.';
  const models = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models', {
          params: { query: { project_id: version.project_id, use: ['chat'] } },
          signal,
        }),
      ),
    [version.project_id],
  );
  return (
    <div className="nx-stack">
      <p>
        A model reads tokens, which are pieces of words. It learns only from the tokens that count:
        the answers and the mark that ends each of them.
      </p>
      <Toolbar label="How the rows are read">
        <SelectField
          label="Base model"
          placeholder={models.status === 'loading' ? 'Loading models' : 'Choose a model'}
          value={modelId}
          onChange={setModelId}
          options={(models.status === 'ready' ? models.data.items : []).map((it) => ({
            value: it.id,
            label: it.sample_data ? `${it.name} (sample data)` : it.name,
          }))}
        />
        <NumberField
          label="Length limit"
          unit="tokens"
          value={text}
          onChange={setText}
          error={
            isRight
              ? null
              : `Enter a whole number from ${formatNumber(LOWEST)} to ${formatNumber(HIGHEST)}.`
          }
        />
      </Toolbar>
      {models.status === 'error' && (
        <ErrorState problem={models.problem} onRetry={models.reload} compact />
      )}
      {modelId ? (
        <ForModel
          key={`${modelId} ${maxLength}`}
          reading={{ versionId: version.id, modelId, maxLength }}
          whyNotNow={whyNotNow}
        />
      ) : (
        <EmptyState title="Choose a base model">
          Each model cuts text into tokens in its own way. Choose the model that you want to train.
        </EmptyState>
      )}
    </div>
  );
}
