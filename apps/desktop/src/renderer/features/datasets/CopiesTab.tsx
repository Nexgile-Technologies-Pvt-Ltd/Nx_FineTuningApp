/** Rows that say the same, and rows that contradict each other. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  Dialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  Load,
  Notice,
  plural,
  type RowSource,
  StatusLabel,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import {
  type Copies,
  page,
  type RowGroup,
  useAction,
  useReloadOn,
  type VersionDetails,
} from './api';
import { Contradiction, DecisionItem, saveNote } from './Contradiction';
import { answer, CheckLabel, origin, question, ReviewLabel } from './labels';
import { type ChosenModel, ModelField } from './ModelField';
import { RunsPanel } from './RunsPanel';

const AT_ONCE = 10;

function useGroups(versionId: string, kind: Array<RowGroup['kind']>, changes: number) {
  return useCursorRows<RowGroup>(
    ({ cursor, limit, signal }) =>
      page(
        engine.GET('/api/v1/datasets/versions/{version_id}/copies/groups', {
          params: { path: { version_id: versionId }, query: { kind, cursor, limit } },
          signal,
        }),
      ),
    [versionId, changes],
    AT_ONCE,
  );
}

/** The rows of a list that are there, and a button for the next ones. */
function More({ rows, total }: { rows: RowSource<RowGroup>; total: number }) {
  if (rows.count >= total) return null;
  return (
    <div className="nx-row">
      <Button busy={rows.loading} onClick={() => rows.onVisible(0, rows.count)}>
        Show more
      </Button>
      <span>
        {rows.count} of {total} are shown.
      </span>
    </div>
  );
}

function loaded(rows: RowSource<RowGroup>): RowGroup[] {
  return Array.from({ length: rows.count }, (_, index) => rows.at(index)).filter(
    (it): it is RowGroup => it !== undefined,
  );
}

function Judge(props: { details: VersionDetails; changes: number; onChanged: () => void }) {
  const { details, changes, onChanged } = props;
  const { version } = details;
  const [judge, setJudge] = useState<ChosenModel | null>(null);
  const [alike, setAlike] = useState(true);
  const [started, setStarted] = useState(0);
  const action = useAction();
  const path = { params: { path: { version_id: version.id } } };
  const waiting = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/copies/to-compare', {
          ...path,
          signal,
        }),
      ),
    [version.id],
  );
  useReloadOn(waiting, changes);
  return (
    <Card title="Let a judge compare the answers">
      <div className="nx-stack">
        <p>
          Without a judge, the app only finds answers with other numbers or dates, and a “yes”
          against a “no”. A judge also understands the words. It compares each pair once.
        </p>
        <Load state={waiting} loadingLabel="Counting the pairs to compare">
          {(it) => {
            const pairs = it.in_groups + (alike ? it.alike : 0);
            return it.in_groups + it.alike === 0 ? (
              <p>There is no pair left to compare.</p>
            ) : (
              <div className="nx-stack">
                <ModelField
                  label="Judge"
                  hint="It decides what a model learns, so its terms have to allow that, as for a teacher."
                  purpose="judge_shaping"
                  projectId={version.project_id}
                  lineId={version.line_id}
                  value={judge}
                  onChange={setJudge}
                />
                <CheckboxField
                  label={`Also compare questions in other words (${plural(it.alike, 'pair', 'pairs')})`}
                  hint="Their questions have many words in common, so they may ask the same."
                  checked={alike}
                  onChange={setAlike}
                />
                {!it.complete && (
                  <Notice tone="warn">
                    This version has too many rows to look for questions in other words.
                  </Notice>
                )}
                {action.problem && <ErrorState problem={action.problem} compact />}
                <div className="nx-row">
                  <Button
                    busy={action.busy}
                    blockedReason={
                      !judge
                        ? 'Choose a judge.'
                        : judge.allowed !== true
                          ? 'The licence gate has not allowed this judge.'
                          : pairs === 0
                            ? 'There is nothing to compare without questions in other words.'
                            : null
                    }
                    onClick={() =>
                      void action.run(async () => {
                        await unwrap(
                          engine.POST('/api/v1/datasets/versions/{version_id}/copies/compare', {
                            ...path,
                            body: { model_id: judge?.id ?? '', alike },
                          }),
                        );
                        announce('The comparison has started.');
                        setStarted((old) => old + 1);
                      })
                    }
                  >
                    Compare {plural(pairs, 'pair', 'pairs')}
                  </Button>
                </div>
              </div>
            );
          }}
        </Load>
        <RunsPanel key={started} versionId={version.id} kinds={['compare']} onEnded={onChanged} />
      </div>
    </Card>
  );
}

function ChooseCopy(props: {
  versionId: string;
  group: RowGroup;
  onMerged: () => void;
  onCancel: () => void;
}) {
  const { versionId, group } = props;
  const action = useAction();
  const rows = group.answers.flatMap((it) => it.rows);
  const count = group.answers.reduce((sum, it) => sum + it.row_count, 0);
  return (
    <div className="nx-stack">
      {count > rows.length && (
        <p>
          {rows.length} of {count} rows are shown. All others are left out too.
        </p>
      )}
      {action.problem && <ErrorState problem={action.problem} compact />}
      <ul className="ds-plain">
        {rows.map(({ row }) => (
          <li key={row.row_id} className="nx-stack ds-run">
            <div>
              <strong dir="auto">{question(row)}</strong>
              <div className="ds-text" dir="auto">
                {answer(row)}
              </div>
            </div>
            <div className="nx-row">
              {row.row_id === group.suggested && <StatusLabel tone="info">Suggested</StatusLabel>}
              {row.left_out === null && group.merged && (
                <StatusLabel tone="good">Kept now</StatusLabel>
              )}
              <CheckLabel check={row.check} />
              <ReviewLabel review={row.review} />
              <span>{row.synthetic ? 'Made up' : origin(row)}</span>
              <span dir="auto">{row.source ?? 'No document'}</span>
            </div>
            <div className="nx-row">
              <Button
                size="small"
                busy={action.busy}
                aria-label={`Keep row ${row.position}: ${question(row)}`}
                onClick={() =>
                  void action.run(async () => {
                    await unwrap(
                      engine.POST('/api/v1/datasets/versions/{version_id}/copies/merge', {
                        params: { path: { version_id: versionId } },
                        body: { groups: [{ name: group.name, keep: row.row_id }] },
                      }),
                    );
                    announce('The other rows are left out.');
                    props.onMerged();
                  })
                }
              >
                Keep only this one
              </Button>
            </div>
          </li>
        ))}
      </ul>
      <div className="nx-row">
        <Button onClick={props.onCancel}>Cancel</Button>
      </div>
    </div>
  );
}

function CopiesList(props: {
  details: VersionDetails;
  copies: Copies;
  changes: number;
  onChanged: () => void;
}) {
  const { copies, changes, onChanged } = props;
  const { version } = props.details;
  const draft = version.state === 'draft';
  const [open, setOpen] = useState<RowGroup | null>(null);
  const action = useAction();
  const rows = useGroups(version.id, ['copies'], changes);
  const path = { params: { path: { version_id: version.id } } };
  const total = copies.copies + copies.merged;
  return (
    <Card
      title="Copies"
      actions={
        draft &&
        copies.spare_rows > 0 && (
          <Button
            variant="primary"
            busy={action.busy}
            onClick={() =>
              void action.run(async () => {
                const { count } = await unwrap(
                  engine.POST('/api/v1/datasets/versions/{version_id}/copies/merge', {
                    ...path,
                    body: { groups: null },
                  }),
                );
                announce(`${plural(count, 'copy is', 'copies are')} left out.`);
                onChanged();
              })
            }
          >
            Merge all, leave out {plural(copies.spare_rows, 'row', 'rows')}
          </Button>
        )
      }
    >
      <div className="nx-stack">
        <p>
          These rows ask nearly the same and give the same answer. A merge keeps one of them: first
          one that a reviewer accepted, then one that a document supports, then a real one.
        </p>
        {action.problem && <ErrorState problem={action.problem} compact />}
        {rows.problem && <ErrorState problem={rows.problem} onRetry={rows.reload} compact />}
        {total === 0 ? (
          <p>No two rows are copies.</p>
        ) : (
          <div className="ds-scroll">
            <table className="ds-table">
              <caption className="nx-sr">Groups of copies</caption>
              <thead>
                <tr>
                  <th scope="col">Question</th>
                  <th scope="col">Answer</th>
                  <th scope="col">Rows</th>
                  <th scope="col">State</th>
                  <th scope="col">Next step</th>
                </tr>
              </thead>
              <tbody>
                {loaded(rows).map((group) => {
                  const all = group.answers.flatMap((it) => it.rows);
                  const kept = all.find((it) => it.row.row_id === group.suggested) ?? all[0];
                  const asked = kept ? question(kept.row) : '';
                  return (
                    <tr key={group.name}>
                      <th scope="row" dir="auto">
                        {asked}
                      </th>
                      <td dir="auto">{kept ? answer(kept.row) : ''}</td>
                      <td>{group.answers.reduce((sum, it) => sum + it.row_count, 0)}</td>
                      <td>
                        {group.merged ? (
                          <StatusLabel tone="good">Merged</StatusLabel>
                        ) : (
                          <StatusLabel tone="warn">Copies</StatusLabel>
                        )}
                      </td>
                      <td>
                        {draft && (
                          <div className="nx-row">
                            <Button
                              size="small"
                              aria-label={`Choose the row to keep: ${asked}`}
                              onClick={() => setOpen(group)}
                            >
                              Choose
                            </Button>
                            {group.merged && (
                              <Button
                                size="small"
                                busy={action.busy}
                                aria-label={`Put the copies back: ${asked}`}
                                onClick={() =>
                                  void action.run(async () => {
                                    await unwrap(
                                      engine.POST(
                                        '/api/v1/datasets/versions/{version_id}/copies/unmerge',
                                        { ...path, body: { names: [group.name] } },
                                      ),
                                    );
                                    announce('The copies are back in the draft.');
                                    onChanged();
                                  })
                                }
                              >
                                Put back
                              </Button>
                            )}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <More rows={rows} total={total} />
      </div>
      <Dialog open={open !== null} title="Which row stays?" onClose={() => setOpen(null)}>
        {open && (
          <ChooseCopy
            versionId={version.id}
            group={open}
            onCancel={() => setOpen(null)}
            onMerged={() => {
              setOpen(null);
              onChanged();
            }}
          />
        )}
      </Dialog>
    </Card>
  );
}

function Contradictions(props: {
  details: VersionDetails;
  copies: Copies;
  changes: number;
  onChanged: () => void;
}) {
  const { copies, changes, onChanged } = props;
  const { version } = props.details;
  const rows = useGroups(version.id, ['contradiction', 'unclear'], changes);
  const action = useAction();
  const [asking, setAsking] = useState(false);
  const total = copies.contradictions + copies.unclear;
  const found = loaded(rows);
  return (
    <Card
      title="Answers that do not agree"
      actions={
        total > 0 && (
          <Button
            icon="download"
            busy={action.busy}
            onClick={() => void action.run(() => saveNote(version.id, {}))}
          >
            Save a note about all
          </Button>
        )
      }
    >
      <div className="nx-stack">
        {action.problem && <ErrorState problem={action.problem} compact />}
        {rows.problem && <ErrorState problem={rows.problem} onRetry={rows.reload} compact />}
        {copies.contradictions > 0 && (
          <Notice
            tone="bad"
            title={`${plural(copies.contradictions, 'question has', 'questions have')} answers that contradict each other`}
          >
            A model cannot learn from both. This version cannot be frozen until you decide which
            answer stays. A decision also holds for later rows from the same documents.
          </Notice>
        )}
        {copies.unclear > 0 && (
          <Notice
            tone="warn"
            title={`${plural(copies.unclear, 'question has', 'questions have')} different answers that nobody has compared`}
            action={
              version.state === 'draft' && (
                <Button size="small" onClick={() => setAsking(true)}>
                  None of them contradict
                </Button>
              )
            }
          >
            They can mean the same, or not. Let a judge compare them below, or decide yourself.
          </Notice>
        )}
        {total === 0 && (
          <EmptyState title="No open contradiction">
            {copies.unclear === 0 && copies.rows_checked > 0
              ? 'No two rows give different answers to the same question.'
              : 'This version has no rows with one question and one answer.'}
          </EmptyState>
        )}
        {found.map((group) => (
          <Contradiction
            key={group.name}
            versionId={version.id}
            group={group}
            draft={version.state === 'draft'}
            canSendBack={copies.can_send_back}
            onDecided={onChanged}
          />
        ))}
        <More rows={rows} total={total} />
      </div>
      <ConfirmDialog
        open={asking}
        title={`Keep all answers of ${plural(copies.unclear, 'question', 'questions')}?`}
        confirmLabel="Keep all answers"
        onClose={() => setAsking(false)}
        onConfirm={async () => {
          const { count } = await unwrap(
            engine.POST('/api/v1/datasets/versions/{version_id}/copies/dismiss', {
              params: { path: { version_id: version.id } },
              body: { names: null, comment: '' },
            }),
          );
          announce(`All answers of ${plural(count, 'question', 'questions')} stay.`);
          onChanged();
        }}
      >
        <p>
          Do this only after you have read them. If two of them do contradict each other, the model
          learns both. You can take each decision back until the version is frozen.
        </p>
      </ConfirmDialog>
    </Card>
  );
}

function Decisions(props: { details: VersionDetails; changes: number; onChanged: () => void }) {
  const { version } = props.details;
  const decisions = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/copies/decisions', {
          params: { path: { version_id: version.id } },
          signal,
        }),
      ),
    [version.id],
  );
  useReloadOn(decisions, props.changes);
  return (
    <Card title="Decisions">
      <Load
        state={decisions}
        loadingLabel="Loading the decisions"
        isEmpty={(it) => it.length === 0}
        whenEmpty={<p>Nobody has decided anything about the rows of this version yet.</p>}
      >
        {(found) => (
          <div className="nx-stack">
            <p>
              They hold for every draft of this {version.line_id ? 'model line' : 'project'}. A
              decision ends when one of its documents gets a new version.
            </p>
            {found.map((ruling) => (
              <DecisionItem
                key={ruling.id}
                versionId={version.id}
                ruling={ruling}
                draft={version.state === 'draft'}
                onUndone={props.onChanged}
              />
            ))}
          </div>
        )}
      </Load>
    </Card>
  );
}

export function CopiesTab(props: { details: VersionDetails; onChanged: () => void }) {
  const { version } = props.details;
  const draft = version.state === 'draft';
  const [changes, setChanges] = useState(0);
  const action = useAction();
  const path = { params: { path: { version_id: version.id } } };
  const copies = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/datasets/versions/{version_id}/copies', { ...path, signal })),
    [version.id],
  );
  useReloadOn(copies, changes);
  const changed = () => {
    setChanges((old) => old + 1);
    props.onChanged();
  };
  return (
    <Load state={copies} loadingLabel="Loading copies and contradictions">
      {(found) => (
        <div className="nx-stack">
          {action.problem && <ErrorState problem={action.problem} compact />}
          {draft && found.out_of_date && (
            <Notice
              tone="warn"
              title={
                found.checked_at === null
                  ? 'Nobody has looked for copies in this version yet'
                  : 'Something changed after the last look'
              }
              action={
                <Button
                  size="small"
                  busy={action.busy}
                  onClick={() =>
                    void action
                      .run(() =>
                        unwrap(
                          engine.POST('/api/v1/datasets/versions/{version_id}/copies/check', path),
                        ),
                      )
                      .then((done) => done && changed())
                  }
                >
                  Look again
                </Button>
              }
            >
              Rows, a document or a decision may be different now. A freeze looks again by itself.
            </Notice>
          )}
          {!found.complete && (
            <Notice tone="warn" title="Not every pair of answers was compared">
              A question has more than 20 different answers. Decide about those that are shown, and
              the others come next.
            </Notice>
          )}
          <Contradictions
            details={props.details}
            copies={found}
            changes={changes}
            onChanged={changed}
          />
          {draft && <Judge details={props.details} changes={changes} onChanged={changed} />}
          <CopiesList
            details={props.details}
            copies={found}
            changes={changes}
            onChanged={changed}
          />
          <Decisions details={props.details} changes={changes} onChanged={changed} />
          {found.checked_at && (
            <p>
              {plural(found.rows_checked, 'row', 'rows')} compared,{' '}
              {formatDateTime(found.checked_at)}. Pairs of a better and a worse answer,
              conversations with several questions, refusals and blind test cases take no part.
            </p>
          )}
        </div>
      )}
    </Load>
  );
}
