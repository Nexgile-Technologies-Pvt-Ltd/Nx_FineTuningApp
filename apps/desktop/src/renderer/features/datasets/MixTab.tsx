/** What a version should consist of: goals for each category, made-up rows, and refusals. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  Dialog,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  plural,
  StatusLabel,
  TextAreaField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { type Mix, type MixCategory, useAction, useMix, type VersionDetails } from './api';
import { GoalsForm, LIMITS } from './GoalsForm';
import type { MadeKind } from './MakeTab';
import { RefusalList } from './RefusalList';

function Shares({ mix }: { mix: Mix }) {
  const { counts, plan } = mix;
  const { settings } = plan;
  const kinds = [
    { name: 'Made-up rows', rows: counts.made_up, most: settings.most_made_up },
    {
      name: 'Questions without an answer in the documents',
      rows: counts.unanswered,
      most: settings.most_unanswered,
    },
    { name: 'Refusals', rows: counts.refusals, most: settings.most_refusals },
  ];
  return (
    <div className="ds-scroll">
      <table className="ds-table">
        <caption className="nx-sr">Kinds of rows and their limits</caption>
        <thead>
          <tr>
            <th scope="col">Kind</th>
            <th scope="col">Rows</th>
            <th scope="col">Share</th>
            <th scope="col">Limit</th>
            <th scope="col">State</th>
          </tr>
        </thead>
        <tbody>
          {kinds.map((it) => (
            <tr key={it.name}>
              <th scope="row">{it.name}</th>
              <td>{formatNumber(it.rows)}</td>
              <td>{counts.rows === 0 ? '–' : formatShare(it.rows / counts.rows)}</td>
              <td>{formatShare(it.most / 100)}</td>
              <td>
                {it.rows * 100 > it.most * counts.rows ? (
                  <StatusLabel tone="bad">Above the limit</StatusLabel>
                ) : (
                  <StatusLabel tone="good">Within the limit</StatusLabel>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function StateOf({ category }: { category: MixCategory }) {
  const { state, missing, spare } = category;
  switch (state) {
    case 'enough':
      return <StatusLabel tone="good">Enough</StatusLabel>;
    case 'short':
      return <StatusLabel tone="warn">{`${formatNumber(missing)} missing`}</StatusLabel>;
    case 'too_many_made_up':
      return (
        <StatusLabel tone="warn">
          {plural(spare, 'made-up row', 'made-up rows')} not needed
        </StatusLabel>
      );
    case 'no_training_documents':
      return <StatusLabel tone="bad">Only test documents</StatusLabel>;
    case 'no_documents':
      return <StatusLabel tone="bad">No documents</StatusLabel>;
  }
}

function Categories(props: {
  mix: Mix;
  draft: boolean;
  busy: boolean;
  onTakeOut: (category: string, count: number) => void;
}) {
  const { mix, draft } = props;
  return (
    <div className="ds-scroll">
      <table className="ds-table">
        <caption className="nx-sr">Categories and their goals</caption>
        <thead>
          <tr>
            <th scope="col">Category</th>
            <th scope="col">Documents</th>
            <th scope="col">Answers</th>
            <th scope="col">Of these made up</th>
            <th scope="col">Goal</th>
            <th scope="col">State</th>
            <th scope="col">Next step</th>
          </tr>
        </thead>
        <tbody>
          {mix.categories.map((it) => (
            <tr key={it.name ?? ''}>
              <th scope="row" dir="auto">
                {it.name ?? 'No category'}
              </th>
              <td>{formatNumber(it.documents)}</td>
              <td>{formatNumber(it.rows)}</td>
              <td>{formatNumber(it.made_up)}</td>
              <td>{it.name === null ? '–' : formatNumber(it.goal)}</td>
              <td>
                {it.name === null ? (
                  <StatusLabel tone="quiet">No goal</StatusLabel>
                ) : (
                  <StateOf category={it} />
                )}
              </td>
              <td>
                {it.state === 'no_documents' && <Link to="/sources">Add documents</Link>}
                {it.state === 'too_many_made_up' && draft && it.name !== null && (
                  <Button
                    size="small"
                    busy={props.busy}
                    aria-label={`Take ${plural(it.spare, 'made-up row', 'made-up rows')} out of ${it.name}`}
                    onClick={() => props.onTakeOut(it.name ?? '', it.spare)}
                  >
                    Take them out
                  </Button>
                )}
                {it.state === 'no_training_documents' && 'Add documents or split again'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function AllowInTest(props: { versionId: string; onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.PUT('/api/v1/datasets/versions/{version_id}/made-up/in-test', {
          params: { path: { version_id: props.versionId } },
          body: { reason: values.reason.trim() },
        }),
      );
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Allow made-up test rows" onCancel={props.onCancel}>
      <Notice tone="warn">
        A test with made-up questions says less about real ones. The reports show your reason.
      </Notice>
      <TextAreaField label="Reason" maxLength={2000} {...form.field('reason')} />
    </Form>
  );
}

function MadeUpInTest(props: {
  mix: Mix;
  versionId: string;
  draft: boolean;
  onTakeOut: () => void;
  onChanged: () => void;
}) {
  const { mix, versionId, draft, onChanged } = props;
  const { made_up_in_test: rows } = mix.counts;
  const { allowed } = mix;
  const [allowing, setAllowing] = useState(false);
  const action = useAction();
  if (rows === 0 && !allowed) return null;
  return (
    <>
      {action.problem && <ErrorState problem={action.problem} compact />}
      {allowed ? (
        <Notice
          tone="warn"
          title={`Made-up rows are allowed in the test data. ${plural(rows, 'is', 'are')} there now.`}
          action={
            draft && (
              <Button
                size="small"
                busy={action.busy}
                onClick={() =>
                  void action.run(async () => {
                    await unwrap(
                      engine.PUT('/api/v1/datasets/versions/{version_id}/made-up/in-test', {
                        params: { path: { version_id: versionId } },
                        body: { reason: null },
                      }),
                    );
                    announce('Made-up rows are no longer allowed in the test data.');
                    onChanged();
                  })
                }
              >
                Do not allow this any more
              </Button>
            )
          }
        >
          <span dir="auto">“{allowed.reason}”</span> {allowed.decided_by},{' '}
          {formatDateTime(allowed.decided_at)}
        </Notice>
      ) : (
        <Notice
          tone="bad"
          title={`${plural(rows, 'made-up row is', 'made-up rows are')} in the test data`}
          action={
            draft && (
              <div className="nx-row">
                <Button size="small" onClick={props.onTakeOut}>
                  Take them out of the test data
                </Button>
                <Button size="small" onClick={() => setAllowing(true)}>
                  Allow with a reason
                </Button>
              </div>
            )
          }
        >
          Test data should only have real questions, so this version cannot be frozen.
        </Notice>
      )}
      <Dialog
        open={allowing}
        title="Allow made-up rows in the test data?"
        onClose={() => setAllowing(false)}
      >
        <AllowInTest
          versionId={versionId}
          onCancel={() => setAllowing(false)}
          onSaved={() => {
            setAllowing(false);
            onChanged();
          }}
        />
      </Dialog>
    </>
  );
}

export function MixTab(props: {
  details: VersionDetails;
  onChanged: () => void;
  onMake: (kind: MadeKind) => void;
}) {
  const { version } = props.details;
  const draft = version.state === 'draft';
  const mix = useMix(version);
  const [editing, setEditing] = useState(false);
  const action = useAction();
  const path = { params: { path: { version_id: version.id } } };
  const changed = () => {
    mix.reload();
    props.onChanged();
  };
  const takeOut = (body: { category?: string; count?: number; only_test: boolean }) =>
    void action.run(async () => {
      const { count } = await unwrap(
        engine.POST('/api/v1/datasets/versions/{version_id}/made-up/take-out', { ...path, body }),
      );
      announce(`${plural(count, 'made-up row is', 'made-up rows are')} left out.`);
      changed();
    });

  return (
    <Load state={mix} loadingLabel="Counting the rows of each category">
      {(found) => (
        <div className="nx-stack">
          {action.problem && <ErrorState problem={action.problem} compact />}
          <MadeUpInTest
            mix={found}
            versionId={version.id}
            draft={draft}
            onTakeOut={() => takeOut({ only_test: true })}
            onChanged={changed}
          />
          {found.to_look_for_again > 0 && (
            <Notice
              tone="warn"
              title={`Documents changed after ${plural(found.to_look_for_again, 'question was', 'questions were')} looked for`}
              action={
                draft && (
                  <Button
                    size="small"
                    busy={action.busy}
                    onClick={() =>
                      void action.run(async () => {
                        await unwrap(
                          engine.POST(
                            '/api/v1/datasets/versions/{version_id}/unanswered/look-again',
                            path,
                          ),
                        );
                        announce('The next check looks for them again.');
                        changed();
                      })
                    }
                  >
                    Look for them again
                  </Button>
                )
              }
            >
              A new document may answer them now. After this step, start the check on “Checks”.
            </Notice>
          )}
          {found.warnings.map((warning) => (
            <Notice key={warning} tone="warn">
              {warning}
            </Notice>
          ))}
          <Card title="Kinds of rows">
            <Shares mix={found} />
          </Card>
          <Card
            title="Categories"
            actions={
              draft && (
                <Button
                  icon="add"
                  blockedReason={
                    found.categories.some((it) => it.state === 'short')
                      ? null
                      : 'No category with documents misses its goal.'
                  }
                  onClick={() => props.onMake('made_up')}
                >
                  Make up rows
                </Button>
              )
            }
          >
            {found.categories.length === 0 ? (
              <p>No row and no passage of this project has a category yet.</p>
            ) : (
              <Categories
                mix={found}
                draft={draft}
                busy={action.busy}
                onTakeOut={(category, count) => takeOut({ category, count, only_test: false })}
              />
            )}
          </Card>
          <Card
            title="Goals and limits"
            actions={draft && !editing && <Button onClick={() => setEditing(true)}>Change</Button>}
          >
            {editing ? (
              <GoalsForm
                versionId={version.id}
                mix={found}
                onCancel={() => setEditing(false)}
                onSaved={() => {
                  setEditing(false);
                  changed();
                }}
              />
            ) : (
              <div className="nx-stack">
                <KeyValueList
                  items={[
                    {
                      label: 'Answers for each category',
                      value: formatNumber(found.plan.settings.goal),
                    },
                    ...LIMITS.map((it) => ({
                      label: it.label,
                      value: formatShare(found.plan.settings[it.name] / 100),
                    })),
                  ]}
                />
                <p>
                  {found.plan.created_at === null
                    ? 'These are proposals of the app.'
                    : `Set by ${found.plan.created_by}, ${formatDateTime(found.plan.created_at)}.`}{' '}
                  They apply to every draft of this {version.line_id ? 'model line' : 'project'}.
                </p>
              </div>
            )}
          </Card>
          <RefusalList versionId={version.id} mix={found} draft={draft} onSaved={changed} />
        </div>
      )}
    </Load>
  );
}
