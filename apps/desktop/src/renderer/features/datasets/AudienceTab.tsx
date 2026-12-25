/** Who may see everything behind a version, who can call the models of its line, and what a person allowed. */
import { EngineError, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  Dialog,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  plural,
  RadioField,
  StatusLabel,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import {
  type Audience,
  type AudienceCheck,
  type AudienceGap,
  type AudienceLimit,
  type Callers,
  lines,
  type Party,
  useAction,
  type Version,
} from './api';

const COMPANY: Party = { kind: 'company', name: 'Everybody at the company', login: null };
const ANYONE: Party = { kind: 'anyone', name: 'Everybody, also outside the company', login: null };
const PROJECT: Party = { kind: 'project', name: 'The people of this project', login: null };

const keyOf = (party: Party) => `${party.kind} ${(party.login ?? '').toLowerCase()}`;
const named = (party: Party) => party.kind === 'person' || party.kind === 'group';

function names(parties: Party[]): string {
  return parties.map((it) => it.name).join(', ');
}

function someOf(documents: string[], count: number): string {
  const more = count - documents.length;
  return more > 0 ? `${documents.join(', ')} and ${formatNumber(more)} more` : documents.join(', ');
}

function Limit({ limit }: { limit: AudienceLimit }) {
  return (
    <tr>
      <th scope="row" dir="auto">
        {limit.is_unknown ? (
          <StatusLabel tone="warn">Nobody knows</StatusLabel>
        ) : limit.parties.length > 0 ? (
          names(limit.parties)
        ) : (
          'Only the people of this project'
        )}
        {limit.without_login.length > 0 && (
          <div className="nx-hint">
            Not counted, because the app does not know their login: {limit.without_login.join(', ')}
          </div>
        )}
      </th>
      <td dir="auto">{someOf(limit.documents, limit.document_count)}</td>
    </tr>
  );
}

function WhoMaySee({ audience }: { audience: Audience }) {
  const { groups, people, limits } = audience;
  const allowed = [...groups, ...people];
  return (
    <Card title="Who may see everything behind this version">
      <div className="nx-stack">
        {audience.everyone ? (
          <p>
            <StatusLabel tone="good">
              {audience.outside_too
                ? 'Everybody, also outside the company'
                : 'Everybody at the company'}
            </StatusLabel>
          </p>
        ) : audience.is_empty ? (
          <Notice tone="warn" title="Only the people of this project">
            Nobody else may see all of it. These cause it:{' '}
            <span dir="auto">{audience.limited_by.join(', ')}</span>.
          </Notice>
        ) : allowed.length > 0 ? (
          <p dir="auto">
            <strong>{allowed.join(', ')}</strong>
            {audience.people_count !== null &&
              ` (${plural(audience.people_count, 'person', 'people')} now)`}
          </p>
        ) : (
          <p>Only people who are on every one of these lists at the same time.</p>
        )}
        {audience.unknown_count > 0 && (
          <p>
            Nobody knows who may see {plural(audience.unknown_count, 'document', 'documents')}, so{' '}
            {audience.unknown_count === 1 ? 'it counts' : 'they count'} as restricted.{' '}
            <Link to="/sources">Say it at their source</Link>
          </p>
        )}
        {audience.rows_without_document > 0 && (
          <p>
            {plural(audience.rows_without_document, 'row names', 'rows name')} no document, for
            example because a file brought them. Nobody knows who may see them, so they count as
            restricted.
          </p>
        )}
        {limits.length > 0 && (
          <div className="ds-scroll">
            <table className="ds-table">
              <caption className="nx-sr">Lists that limit the audience, the shortest first</caption>
              <thead>
                <tr>
                  <th scope="col">Who may see it</th>
                  <th scope="col">Documents</th>
                </tr>
              </thead>
              <tbody>
                {limits.map((it) => (
                  <Limit key={`${it.is_unknown} ${it.parties.map(keyOf).join()}`} limit={it} />
                ))}
              </tbody>
            </table>
          </div>
        )}
        {audience.limit_count > limits.length && (
          <p>{formatNumber(audience.limit_count - limits.length)} more lists are not shown.</p>
        )}
      </div>
    </Card>
  );
}

type Circle = 'project' | 'some' | 'company' | 'anyone';

function circleOf(parties: Party[]): Circle {
  if (parties.some((it) => it.kind === 'anyone')) return 'anyone';
  if (parties.some((it) => it.kind === 'company')) return 'company';
  return parties.some(named) ? 'some' : 'project';
}

/** An email address is a person. Everything else is a group. */
function typed(text: string): Party[] {
  return lines(text).map((line) => {
    const login = line.trim();
    return { kind: login.includes('@') ? 'person' : 'group', name: login, login };
  });
}

function CallersForm(props: {
  lineId: string;
  callers: Party[];
  choices: Party[];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { lineId, callers, choices } = props;
  const chosen = callers.filter(named);
  const all = [...new Map([...choices, ...chosen].map((it) => [keyOf(it), it])).values()];
  const [needsReason, setNeedsReason] = useState(false);
  const form = useForm({
    initial: {
      circle: circleOf(callers),
      some: new Set(chosen.map(keyOf)),
      more: '',
      reason: '',
    },
    validate: (values) => ({
      more:
        values.circle === 'some' && values.some.size === 0 && !values.more.trim()
          ? 'Choose a group, or enter somebody.'
          : null,
      reason: needsReason && !values.reason.trim() ? 'Write a reason.' : null,
    }),
    onSubmit: async (values) => {
      const parties = {
        project: [PROJECT],
        some: [...all.filter((it) => values.some.has(keyOf(it))), ...typed(values.more)],
        company: [COMPANY],
        anyone: [ANYONE],
      }[values.circle];
      try {
        await unwrap(
          engine.PUT('/api/v1/datasets/lines/{line_id}/callers', {
            params: { path: { line_id: lineId } },
            body: { parties, reason: values.reason.trim() || null },
          }),
        );
      } catch (error) {
        if (error instanceof EngineError && error.code === 'datasets.audience_too_wide')
          setNeedsReason(true);
        throw error;
      }
      announce('Who can call the models is saved.');
      props.onSaved();
    },
  });
  const some = form.field('some');
  return (
    <Form form={form} submitLabel="Save" onCancel={props.onCancel}>
      <RadioField<Circle>
        label="Who can ask the models of this line?"
        hint="Count everybody who uses an agent, a chat window or a program that sends them requests."
        options={[
          { value: 'project', label: 'Only the people of this project' },
          { value: 'some', label: 'These groups and people' },
          { value: 'company', label: 'Everybody at the company' },
          { value: 'anyone', label: 'Everybody, also outside the company' },
        ]}
        {...form.field('circle')}
      />
      {form.values.circle === 'some' && (
        <>
          {all.length > 0 && (
            <fieldset className="nx-field nx-fieldset">
              <legend className="nx-label">Groups and people that the app knows</legend>
              {all.map((it) => (
                <CheckboxField
                  key={keyOf(it)}
                  label={it.name}
                  {...(it.login !== it.name && { hint: it.login ?? '' })}
                  checked={some.value.has(keyOf(it))}
                  onChange={(checked) => {
                    const next = new Set(some.value);
                    if (checked) next.add(keyOf(it));
                    else next.delete(keyOf(it));
                    some.onChange(next);
                  }}
                />
              ))}
            </fieldset>
          )}
          <TextAreaField
            label="Others"
            hint="One on each line: the email address of a person, or the ID of a group at your login service."
            optional
            {...form.field('more')}
          />
        </>
      )}
      {needsReason && (
        <TextAreaField
          label="Why may they use it all the same?"
          hint="The reason is kept with your name."
          maxLength={2000}
          {...form.field('reason')}
        />
      )}
    </Form>
  );
}

function AllowForm(props: {
  versionId: string;
  lineId: string;
  reasons: string[];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/datasets/versions/{version_id}/audience/overrides', {
          params: { path: { version_id: props.versionId } },
          body: { line_id: props.lineId, reason: values.reason.trim() },
        }),
      );
      announce('Your decision is saved.');
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Allow it" onCancel={props.onCancel}>
      <Reasons reasons={props.reasons} />
      <Notice tone="warn">
        A model can repeat what it learned to everybody who can ask it. It cannot tell people apart.
        Your decision ends when somebody else can ask, or when fewer people may see a document.
      </Notice>
      <TextAreaField
        label="Reason"
        hint="It is kept with your name."
        maxLength={2000}
        {...form.field('reason')}
      />
    </Form>
  );
}

function Reasons({ reasons }: { reasons: string[] }) {
  return (
    <ul className="ds-plain">
      {reasons.map((it) => (
        <li key={it} dir="auto">
          {it}
        </li>
      ))}
    </ul>
  );
}

function gapText(gap: AudienceGap): string {
  return `${gap.party.name}: ${someOf(gap.documents, gap.document_count)}`;
}

function Decisions(props: { callers: Callers; onChanged: () => void }) {
  const action = useAction();
  const { overrides } = props.callers;
  if (overrides.length === 0) return null;
  return (
    <Card title="Decisions of people">
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="ds-scroll">
        <table className="ds-table">
          <caption className="nx-sr">
            Who was allowed although they may not see all documents
          </caption>
          <thead>
            <tr>
              <th scope="col">Allowed for, and what they may not see</th>
              <th scope="col">Reason</th>
              <th scope="col">Decided by</th>
              <th scope="col">State</th>
            </tr>
          </thead>
          <tbody>
            {overrides.map((it) => (
              <tr key={it.id}>
                <th scope="row">
                  <Reasons reasons={it.allowed.map(gapText)} />
                </th>
                <td dir="auto">{it.reason}</td>
                <td>
                  <span dir="auto">{it.made_by}</span>, {formatDateTime(it.made_at)}
                </td>
                <td>
                  {it.ended_at ? (
                    <StatusLabel tone="quiet">
                      {`Taken back by ${it.ended_by}, ${formatDateTime(it.ended_at)}`}
                    </StatusLabel>
                  ) : (
                    <Button
                      size="small"
                      busy={action.busy}
                      aria-label={`Take back the decision of ${formatDateTime(it.made_at)}`}
                      onClick={() =>
                        void action.run(async () => {
                          await unwrap(
                            engine.POST('/api/v1/datasets/audience/overrides/{override_id}/end', {
                              params: { path: { override_id: it.id } },
                            }),
                          );
                          announce('The decision is taken back. A live model stays on.');
                          props.onChanged();
                        })
                      }
                    >
                      Take back
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Narrowed({ check }: { check: AudienceCheck }) {
  const { narrowed } = check;
  if (narrowed.length === 0) return null;
  return (
    <Notice
      tone="warn"
      title={`Fewer people may see ${plural(narrowed.length, 'document', 'documents')} than when this version was frozen`}
    >
      <p dir="auto">{someOf(narrowed.slice(0, 10), narrowed.length)}</p>
      <p>
        A model that learned from this version still knows them. It stays on until you decide. You
        can:
      </p>
      <ul>
        <li>change below who can ask the models of this line,</li>
        <li>train a new version without these documents, and switch to it,</li>
        <li>
          or say on <Link to="/sources/access">the page about access</Link> why it may stay as it
          is. Then this message goes away.
        </li>
      </ul>
    </Notice>
  );
}

function WhoCanCall(props: {
  version: Version;
  lineId: string;
  found: { callers: Callers; check: AudienceCheck; choices: Party[] };
  onChanged: () => void;
}) {
  const { version, lineId, onChanged } = props;
  const { callers, check, choices } = props.found;
  const [asking, setAsking] = useState<'callers' | 'allow' | null>(null);
  const close = () => setAsking(null);
  const saved = () => {
    close();
    onChanged();
  };
  const allowed = check.gaps.filter((it) => it.override_id);
  return (
    <>
      <Narrowed check={check} />
      <Card
        title="Who can ask the models of this model line"
        actions={<Button onClick={() => setAsking('callers')}>Change</Button>}
      >
        <div className="nx-stack">
          <p dir="auto">
            <strong>{names(callers.parties)}</strong>
          </p>
          {callers.said_at ? (
            <p>
              <span dir="auto">{callers.said_by}</span> said this on{' '}
              {formatDateTime(callers.said_at)}.
            </p>
          ) : (
            <Notice tone="info">
              Nobody has said this yet, so only the people of this project count. The app cannot see
              who uses an agent. If others use the model, say it here before it goes live.
            </Notice>
          )}
          {check.allowed ? (
            <p>
              <StatusLabel tone="good">
                {allowed.length > 0
                  ? 'Allowed by a person, with a reason'
                  : 'They may see everything behind this version'}
              </StatusLabel>
            </p>
          ) : (
            <Notice
              tone="bad"
              title="A model from this version must not answer them"
              action={
                <Button size="small" onClick={() => setAsking('allow')}>
                  Allow it with a reason
                </Button>
              }
            >
              <Reasons reasons={check.reasons} />
            </Notice>
          )}
        </div>
      </Card>
      <Decisions callers={callers} onChanged={onChanged} />
      <Dialog
        open={asking === 'callers'}
        title="Who can ask the models of this model line?"
        onClose={close}
      >
        <CallersForm
          lineId={lineId}
          callers={callers.parties}
          choices={choices}
          onSaved={saved}
          onCancel={close}
        />
      </Dialog>
      <Dialog
        open={asking === 'allow'}
        title="Allow it although they may not see all documents?"
        onClose={close}
      >
        <AllowForm
          versionId={version.id}
          lineId={lineId}
          reasons={check.reasons}
          onSaved={saved}
          onCancel={close}
        />
      </Dialog>
    </>
  );
}

export function AudienceTab({ version, onChanged }: { version: Version; onChanged: () => void }) {
  const lineId = version.line_id;
  const path = { params: { path: { version_id: version.id } } };
  const audience = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/datasets/versions/{version_id}/audience', { ...path, signal })),
    [version.id],
  );
  const calls = useRequest(
    async (signal) => {
      if (!lineId) return null;
      const [callers, check, choices] = await Promise.all([
        unwrap(
          engine.GET('/api/v1/datasets/lines/{line_id}/callers', {
            params: { path: { line_id: lineId } },
            signal,
          }),
        ),
        unwrap(
          engine.GET('/api/v1/datasets/versions/{version_id}/audience/check', {
            params: { path: { version_id: version.id }, query: { line_id: lineId } },
            signal,
          }),
        ),
        unwrap(
          engine.GET('/api/v1/datasets/versions/{version_id}/audience/parties', {
            ...path,
            signal,
          }),
        ),
      ]);
      return { callers, check, choices };
    },
    [version.id, lineId],
  );
  return (
    <div className="nx-stack">
      <Load state={audience} loadingLabel="Asking who may see the documents">
        {(found) => <WhoMaySee audience={found} />}
      </Load>
      <Load state={calls} loadingLabel="Comparing it with who can ask the models">
        {(found) =>
          lineId && found ? (
            <WhoCanCall
              version={version}
              lineId={lineId}
              found={found}
              onChanged={() => {
                calls.reload();
                onChanged();
              }}
            />
          ) : (
            <p>
              This dataset belongs to no model line, so no model is opened from it. The app compares
              the audience with the people who can ask a model when it is used in a model line.
            </p>
          )
        }
      </Load>
    </div>
  );
}
