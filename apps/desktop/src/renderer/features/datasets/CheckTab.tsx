/** Check whether the passages support the answers, and measure how good that check is. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  EmptyState,
  ErrorState,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  plural,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { type SampleRow, type SupportStatus, useAction, type VersionDetails } from './api';
import { CHECK } from './labels';
import { type ChosenModel, ModelField } from './ModelField';
import { PreferenceCard } from './PreferenceCard';
import { RunProblem } from './RunProblem';
import { RunsPanel } from './RunsPanel';

const RESULTS = ['passed', 'review', 'unsure', 'failed'] as const;
const NO_JUDGE = 'Without a judge, only numbers, dates and names are compared with the passages.';

function StartCheck(props: {
  details: VersionDetails;
  status: SupportStatus;
  onStarted: () => void;
}) {
  const { status } = props;
  const { version } = props.details;
  const [judge, setJudge] = useState<ChosenModel | null>(null);
  const [again, setAgain] = useState(false);
  const action = useAction();
  const checked = RESULTS.reduce((sum, it) => sum + (status.results[it] ?? 0), 0);
  const rows =
    status.waiting + (judge ? status.only_for_judge : 0) + (again ? checked + status.rejected : 0);
  const ownWork = version.teachers.some((teacher) => teacher.model_id === judge?.id);
  const wrong =
    rows === 0
      ? status.only_for_judge > 0
        ? 'Only pairs without a passage are left. Choose a judge for them.'
        : 'Every row that cites a passage has a result.'
      : judge && judge.allowed !== true
        ? 'The licence gate has not allowed this judge.'
        : null;
  return (
    <div className="nx-stack">
      <ModelField
        label="Judge"
        hint="The model that compares each answer with its passages. It decides which rows a model learns from, so its terms have to allow that, as for a teacher."
        purpose="judge_shaping"
        projectId={version.project_id}
        lineId={version.line_id}
        none="No judge, only simple rules"
        value={judge}
        onChange={setJudge}
      />
      {!judge && <Notice tone="info">{NO_JUDGE} Such a check marks no row as “Supported”.</Notice>}
      {ownWork && (
        <Notice tone="warn" title="This model checks its own work">
          It also wrote rows of this version. A model often overlooks its own mistakes, so choose
          another judge if you can.
        </Notice>
      )}
      <CheckboxField
        label="Also check rows again that have a result already"
        checked={again}
        onChange={setAgain}
      />
      {action.problem && <RunProblem problem={action.problem} />}
      <div className="nx-row">
        <Button
          variant="primary"
          busy={action.busy}
          blockedReason={wrong}
          onClick={() =>
            void action.run(async () => {
              await unwrap(
                engine.POST('/api/v1/datasets/versions/{version_id}/support', {
                  params: { path: { version_id: version.id } },
                  body: { model_id: judge?.id ?? null, again },
                }),
              );
              announce('The check has started.');
              props.onStarted();
            })
          }
        >
          {rows === 0 ? 'Check rows' : `Check ${plural(rows, 'row', 'rows')}`}
        </Button>
      </div>
    </div>
  );
}

function JudgeSample(props: { versionId: string; onJudged: () => void }) {
  const { versionId } = props;
  const [done, setDone] = useState(0);
  const action = useAction();
  const sample = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/support/sample', {
          params: { path: { version_id: versionId } },
          signal,
        }),
      ),
    [versionId],
  );
  const say = (row: SampleRow, supported: boolean) =>
    void action.run(async () => {
      await unwrap(
        engine.PUT('/api/v1/datasets/versions/{version_id}/support/sample/{row_id}', {
          params: { path: { version_id: versionId, row_id: row.row_id } },
          body: { supported },
        }),
      );
      setDone((old) => old + 1);
      props.onJudged();
    });
  return (
    <Load state={sample} loadingLabel="Choosing rows">
      {(rows) => {
        const row = rows[done];
        if (!row) {
          return (
            <EmptyState
              title={rows.length === 0 ? 'No checked row to judge' : 'All of these are judged'}
            >
              {rows.length === 0
                ? 'Run the check first. Then judge some of its rows yourself.'
                : 'Close this and start again for more rows.'}
            </EmptyState>
          );
        }
        return (
          <section className="nx-stack" aria-label="Row to judge">
            <p aria-live="polite">
              Row {formatNumber(done + 1)} of {formatNumber(rows.length)}. What the check said is
              not shown, so that it does not lead you.
            </p>
            {row.passages.map((passage) => (
              <blockquote key={passage} className="ds-text ds-quote" dir="auto">
                {passage || 'This passage is gone.'}
              </blockquote>
            ))}
            <dl className="ds-pairs">
              <div>
                <dt dir="auto">{row.question}</dt>
                <dd dir="auto">{row.answer}</dd>
              </div>
            </dl>
            <p>Does the text above support every part of the answer?</p>
            {action.problem && <ErrorState problem={action.problem} compact />}
            <div className="nx-row">
              <Button variant="primary" busy={action.busy} onClick={() => say(row, true)}>
                Yes, all of it
              </Button>
              <Button busy={action.busy} onClick={() => say(row, false)}>
                No, or only a part
              </Button>
              <Button onClick={() => setDone((old) => old + 1)}>Skip</Button>
            </div>
          </section>
        );
      }}
    </Load>
  );
}

function HowGood(props: { versionId: string; status: SupportStatus; onJudged: () => void }) {
  const { accuracy } = props.status;
  const [judging, setJudging] = useState(false);
  const judged = accuracy.right + accuracy.wrong + accuracy.unsure;
  return (
    <Card
      title="How good is the check?"
      actions={
        <Button aria-expanded={judging} onClick={() => setJudging((old) => !old)}>
          {judging ? 'Stop judging' : 'Judge some rows'}
        </Button>
      }
    >
      <div className="nx-stack">
        {judged === 0 ? (
          <p>
            Nobody has judged a row yet, so nobody knows. Judge about 30 rows yourself, and compare.
          </p>
        ) : (
          <>
            <KeyValueList
              items={[
                { label: 'Rows judged by a person', value: formatNumber(judged) },
                { label: 'The check was right', value: formatNumber(accuracy.right) },
                { label: 'The check was wrong', value: formatNumber(accuracy.wrong) },
                { label: 'The check was unsure', value: formatNumber(accuracy.unsure) },
              ]}
            />
            {accuracy.wrong > 0 && (
              <p>
                It let {plural(accuracy.passed_without_support, 'row', 'rows')} through that the
                passage does not support, and rejected{' '}
                {plural(accuracy.failed_with_support, 'row', 'rows')} that it does support.
              </p>
            )}
            {judged < 30 && (
              <Notice tone="info">
                {plural(judged, 'row is', 'rows are')} few. A single row changes the picture.
              </Notice>
            )}
          </>
        )}
        {judging && <JudgeSample versionId={props.versionId} onJudged={props.onJudged} />}
      </div>
    </Card>
  );
}

export function CheckTab(props: {
  details: VersionDetails;
  onChanged: () => void;
  onShowRejected: () => void;
}) {
  const { version } = props.details;
  const [started, setStarted] = useState(0);
  const status = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/support', {
          params: { path: { version_id: version.id } },
          signal,
        }),
      ),
    [version.id],
  );
  const reload = () => {
    if (status.status === 'ready') status.reload();
  };
  return (
    <Load state={status} loadingLabel="Loading the results of the check">
      {(found) => (
        <div className="nx-stack">
          {version.kinds.includes('preference') && <PreferenceCard version={version} />}
          <Card title="Do the passages support the answers?">
            <div className="nx-stack">
              <p>
                “Supported” means that the passage says what the answer says. It does not mean that
                the passage is right or up to date.
              </p>
              {version.kinds.includes('preference') && (
                <p>
                  For a pair, the check also compares both answers. A pair passes when the better
                  answer is right, the worse one is wrong, and they differ in more than layout and
                  length. That takes a judge.
                </p>
              )}
              <KeyValueList
                items={[
                  ...RESULTS.map((it) => ({
                    label: it === 'failed' ? `${CHECK.failed}, but kept by a person` : CHECK[it],
                    value: formatNumber(found.results[it] ?? 0),
                  })),
                  { label: 'Rejected and left out', value: formatNumber(found.rejected) },
                  { label: 'Not checked yet', value: formatNumber(found.waiting) },
                  { label: 'Without a passage', value: formatNumber(found.without_passage) },
                  ...(found.only_for_judge > 0
                    ? [
                        {
                          label: 'Pairs among them, for a judge only',
                          value: formatNumber(found.only_for_judge),
                        },
                      ]
                    : []),
                ]}
              />
              {found.rejected > 0 && (
                <div className="nx-row">
                  <Button onClick={props.onShowRejected}>
                    {`Show ${plural(found.rejected, 'rejected row', 'rejected rows')}`}
                  </Button>
                </div>
              )}
              {version.state === 'draft' && (
                <StartCheck
                  details={props.details}
                  status={found}
                  onStarted={() => setStarted((old) => old + 1)}
                />
              )}
            </div>
          </Card>
          <Card title="Runs">
            <RunsPanel
              key={started}
              versionId={version.id}
              kinds={['support']}
              onEnded={() => {
                reload();
                props.onChanged();
              }}
            />
          </Card>
          <HowGood versionId={version.id} status={found} onJudged={reload} />
        </div>
      )}
    </Load>
  );
}
