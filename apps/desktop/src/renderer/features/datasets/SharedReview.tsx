/** Several experts judge the same rows: who does what, how much they agree, and what is unclear. */
import { unwrap } from '@nexgile/api-client';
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
  NumberField,
  parseNumber,
  plural,
  StatusLabel,
  TextAreaField,
  type Tone,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type FormEvent, Fragment, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import {
  type SharedCategory,
  type SharedPlan,
  type SharedPlanView,
  type SharedReview as Shared,
  useAction,
  type Version,
} from './api';

type State = SharedCategory['state'];

const STATE: Record<State, { tone: Tone; label: string }> = {
  not_started: { tone: 'warn', label: 'Not judged yet' },
  waiting: { tone: 'info', label: 'Answers are missing' },
  grew: { tone: 'warn', label: 'Needs a new round' },
  below: { tone: 'bad', label: 'Too little agreement' },
  allowed: { tone: 'warn', label: 'Allowed with a reason' },
  met: { tone: 'good', label: 'Enough agreement' },
};

const nameOf = (category: string | null) => category ?? 'No category';
const alphaOf = (alpha: number) =>
  formatNumber(alpha, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** The categories of a version that have rows, and those that the plan names already. */
function categoriesOf(version: Version, plan: SharedPlan | null): (string | null)[] {
  const counts = version.rows_by_category;
  const without = version.row_count - Object.values(counts).reduce((sum, n) => sum + n, 0);
  const named = plan?.categories.map((it) => it.category) ?? [];
  const texts = [...Object.keys(counts), ...named.filter((it) => it !== null)];
  const found: (string | null)[] = [...new Set(texts)].sort((a, b) => a.localeCompare(b));
  if (without > 0 || named.includes(null)) found.push(null);
  return found;
}

interface Limits {
  reviewers: string;
  rows: string;
  days: string;
  minimum: string;
}

const LIMITS = [
  {
    name: 'reviewers',
    label: 'Experts for each row',
    hint: 'When they disagree, another person decides.',
    from: 2,
    to: 5,
  },
  {
    name: 'rows',
    label: 'Rows of each category',
    hint: 'With fewer than 20, one answer changes the agreement a lot.',
    from: 5,
    to: 500,
  },
  {
    name: 'days',
    label: 'Days for an answer',
    hint: 'After that, the row goes to another expert.',
    from: 1,
    to: 90,
  },
] as const;

function PlanForm(props: {
  version: Version;
  view: SharedPlanView;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { version, view } = props;
  const { plan, people } = view;
  const categories = categoriesOf(version, plan);
  const [judges, setJudges] = useState<ReadonlyMap<string | null, ReadonlySet<string>>>(
    () => new Map(plan?.categories.map((it) => [it.category, new Set(it.experts)])),
  );
  const [deciders, setDeciders] = useState<ReadonlySet<string>>(() => new Set(plan?.deciders));
  const [limits, setLimits] = useState<Limits>({
    reviewers: String(plan?.reviewers ?? 2),
    rows: String(plan?.rows ?? 30),
    days: String(plan?.days ?? 7),
    minimum: formatNumber(plan?.minimum ?? 0.667, { maximumFractionDigits: 3 }),
  });
  const [tried, setTried] = useState(false);
  const action = useAction();

  const flip = (old: ReadonlySet<string> | undefined, id: string) => {
    const next = new Set(old);
    if (!next.delete(id)) next.add(id);
    return next;
  };
  const whole = (name: (typeof LIMITS)[number]['name'], from: number, to: number) => {
    const value = parseNumber(limits[name]);
    return value === null || !Number.isInteger(value) || value < from || value > to
      ? `Enter a whole number from ${from} to ${to}.`
      : null;
  };
  const least = parseNumber(limits.minimum);
  const wrongLeast =
    least === null || least < 0 || least > 1 ? 'Enter a number from 0 to 1, such as 0.8.' : null;
  const chosen = categories
    .map((category) => ({ category, experts: [...(judges.get(category) ?? [])] }))
    .filter((it) => it.experts.length > 0);
  const reviewers = parseNumber(limits.reviewers) ?? 2;
  const short = chosen.find(
    (it) => ![...deciders].some((id) => it.experts.filter((one) => one !== id).length >= reviewers),
  );
  const wrongPeople =
    chosen.length === 0
      ? 'Choose the experts of at least one category.'
      : deciders.size === 0
        ? 'Choose who decides when the experts disagree.'
        : short
          ? `${nameOf(short.category)} needs ${reviewers} experts, and another person who decides.`
          : null;

  const save = (event: FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (wrongPeople || wrongLeast || LIMITS.some((it) => whole(it.name, it.from, it.to))) return;
    void action.run(async () => {
      await unwrap(
        engine.PUT('/api/v1/datasets/shared-review/plan', {
          body: {
            project_id: version.project_id,
            line_id: version.line_id,
            plan: {
              categories: chosen,
              deciders: [...deciders],
              reviewers,
              rows: parseNumber(limits.rows) ?? 30,
              days: parseNumber(limits.days) ?? 7,
              minimum: least ?? 0.667,
            },
          },
        }),
      );
      announce('The plan is saved.');
      props.onSaved();
    });
  };

  return (
    <form className="nx-stack" aria-label="Plan for the experts" noValidate onSubmit={save}>
      <div className="ds-scroll">
        <table className="ds-table">
          <caption className="nx-sr">Who judges which category</caption>
          <thead>
            <tr>
              <th scope="col">Category</th>
              {people.map((person) => (
                <th key={person.id} scope="col" title={person.email ?? undefined}>
                  {person.name}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {categories.map((category) => (
              <tr key={category ?? ''}>
                <th scope="row" dir="auto">
                  {nameOf(category)}
                </th>
                {people.map((person) => (
                  <td key={person.id}>
                    <input
                      type="checkbox"
                      aria-label={`${person.name} judges ${nameOf(category)}`}
                      checked={judges.get(category)?.has(person.id) ?? false}
                      onChange={() =>
                        setJudges((old) =>
                          new Map(old).set(category, flip(old.get(category), person.id)),
                        )
                      }
                    />
                  </td>
                ))}
              </tr>
            ))}
            <tr>
              <th scope="row">Decides when they disagree</th>
              {people.map((person) => (
                <td key={person.id}>
                  <input
                    type="checkbox"
                    aria-label={`${person.name} decides when experts disagree`}
                    checked={deciders.has(person.id)}
                    onChange={() => setDeciders((old) => flip(old, person.id))}
                  />
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>
      {tried && wrongPeople && (
        <div role="alert">
          <Notice tone="bad">{wrongPeople}</Notice>
        </div>
      )}
      <p className="nx-hint">
        A category without an expert is not judged, and does not stop a freeze. Nobody gets a row
        that they wrote, or one from a document that names them as its author.
      </p>
      {LIMITS.map((it) => (
        <NumberField
          key={it.name}
          label={it.label}
          hint={it.hint}
          value={limits[it.name]}
          error={tried ? whole(it.name, it.from, it.to) : null}
          onChange={(value) => setLimits((old) => ({ ...old, [it.name]: value }))}
        />
      ))}
      <NumberField
        label="Lowest agreement for a release"
        hint="Krippendorff's alpha, from 0 to 1. Many researchers ask for 0.8, and take nothing below 0.667."
        value={limits.minimum}
        error={tried ? wrongLeast : null}
        onChange={(minimum) => setLimits((old) => ({ ...old, minimum }))}
      />
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        <Button type="submit" variant="primary" busy={action.busy}>
          Save the plan
        </Button>
        <Button onClick={props.onCancel}>Cancel</Button>
      </div>
    </form>
  );
}

function RoundForm(props: {
  version: Version;
  shared: Shared;
  onStarted: (said: string) => void;
  onCancel: () => void;
}) {
  const { version, shared } = props;
  const [chosen, setChosen] = useState<ReadonlySet<string | null>>(
    () =>
      new Set(
        shared.categories
          .filter((it) => it.state === 'not_started' || it.state === 'grew' || it.state === 'below')
          .map((it) => it.category),
      ),
  );
  const action = useAction();
  const dropped = shared.categories
    .filter((it) => chosen.has(it.category) && it.from_version === null)
    .reduce((sum, it) => sum + it.waiting, 0);
  return (
    <section className="nx-stack" aria-label="New round">
      <fieldset className="nx-field nx-fieldset">
        <legend className="nx-label">Which categories</legend>
        {shared.categories.map((it) => (
          <CheckboxField
            key={it.category ?? ''}
            label={nameOf(it.category)}
            hint={STATE[it.state].label}
            checked={chosen.has(it.category)}
            onChange={() =>
              setChosen((old) => {
                const next = new Set(old);
                if (!next.delete(it.category)) next.add(it.category);
                return next;
              })
            }
          />
        ))}
      </fieldset>
      <p>
        The app gives each row to several experts. It takes rows that nobody has reviewed. When too
        few of them are left, it takes reviewed rows too, and the new decision replaces the old one.
        Rows that experts have judged with this rubric do not come again.
      </p>
      {dropped > 0 && (
        <Notice tone="warn">
          {plural(dropped, 'answer is', 'answers are')} still missing from the last round of these
          categories. The app does not wait for them any more.
        </Notice>
      )}
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        <Button
          variant="primary"
          busy={action.busy}
          blockedReason={chosen.size === 0 ? 'Choose a category first.' : null}
          onClick={() =>
            void action.run(async () => {
              const round = await unwrap(
                engine.POST('/api/v1/datasets/versions/{version_id}/shared-review/rounds', {
                  params: { path: { version_id: version.id } },
                  body: { categories: [...chosen] },
                }),
              );
              const passed =
                round.passed_over > 0
                  ? ` ${plural(round.passed_over, 'row was', 'rows were')} passed over, because too few experts may judge ${round.passed_over === 1 ? 'it' : 'them'}.`
                  : '';
              props.onStarted(
                `${plural(round.rows, 'row is', 'rows are')} with the experts now.${passed}`,
              );
            })
          }
        >
          Give the rows to the experts
        </Button>
        <Button onClick={props.onCancel}>Cancel</Button>
      </div>
    </section>
  );
}

function PermitForm(props: { version: Version; category: SharedCategory; onDone: () => void }) {
  const { version, category, onDone } = props;
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/datasets/versions/{version_id}/shared-review/permits', {
          params: { path: { version_id: version.id } },
          body: { category: category.category, reason: values.reason.trim() },
        }),
      );
      announce('The category is allowed.');
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Allow the release" onCancel={onDone}>
      <p>
        The experts said the same about {formatNumber(category.agreement.same)} of{' '}
        {plural(category.agreement.rows, 'row', 'rows')}. Your name and your reason stay with this
        version.
      </p>
      <TextAreaField label="Why is this good enough?" maxLength={5000} {...form.field('reason')} />
    </Form>
  );
}

function Agreement({ it }: { it: SharedCategory }) {
  const { agreement } = it;
  if (agreement.rows === 0) return '–';
  return agreement.alpha === null ? 'always the same answer' : alphaOf(agreement.alpha);
}

function Categories(props: {
  shared: Shared;
  canAllow: boolean;
  onAllow: (category: SharedCategory) => void;
}) {
  const { shared, canAllow, onAllow } = props;
  return (
    <div className="ds-scroll">
      <table className="ds-table">
        <caption className="nx-sr">Agreement of the experts for each category</caption>
        <thead>
          <tr>
            <th scope="col">Category</th>
            <th scope="col">Krippendorff's alpha</th>
            <th scope="col">From</th>
            <th scope="col">Same answer</th>
            <th scope="col">Missing</th>
            <th scope="col">State</th>
          </tr>
        </thead>
        <tbody>
          {shared.categories.map((it) => (
            <tr key={it.category ?? ''}>
              <th scope="row" dir="auto">
                {nameOf(it.category)}
              </th>
              <td>
                <Agreement it={it} />
                {it.earlier.length > 0 && (
                  <div className="nx-hint">
                    With earlier rubrics:{' '}
                    {it.earlier
                      .map((one) => (one.alpha === null ? '–' : alphaOf(one.alpha)))
                      .join(', ')}
                  </div>
                )}
              </td>
              <td>
                {plural(it.agreement.rows, 'row', 'rows')} of {formatNumber(it.sample)}
                {it.few && <div className="nx-hint">Few rows: one answer changes it a lot</div>}
                {it.from_version !== null && (
                  <div className="nx-hint">Judged in version {it.from_version}</div>
                )}
              </td>
              <td>
                {it.agreement.rows === 0
                  ? '–'
                  : `${formatNumber(it.agreement.same)} of ${formatNumber(it.agreement.rows)}`}
              </td>
              <td>
                {it.waiting === 0 &&
                  it.disputed === 0 &&
                  (it.state === 'not_started' ? '–' : 'nothing')}
                {it.waiting > 0 && <div>{plural(it.waiting, 'answer', 'answers')}</div>}
                {it.late > 0 && <div className="nx-hint">{formatNumber(it.late)} late</div>}
                {it.nobody > 0 && (
                  <div className="nx-hint">
                    {formatNumber(it.nobody)} without an expert. Add one to the plan
                  </div>
                )}
                {it.disputed > 0 && <div>{plural(it.disputed, 'decision', 'decisions')}</div>}
              </td>
              <td>
                <StatusLabel tone={STATE[it.state].tone}>{STATE[it.state].label}</StatusLabel>
                {it.agreement.lopsided && (
                  <div className="nx-hint">
                    Nearly every answer here is the same one, so this measure can mislead: one
                    different answer pulls it down a lot. Look at some rows yourself.
                  </div>
                )}
                {it.state === 'allowed' && (
                  <div className="nx-hint" dir="auto">
                    {it.allowed_by}, {formatDateTime(it.allowed_at)}: {it.allowed_reason}
                  </div>
                )}
                {it.state === 'below' && it.agreement.lopsided && canAllow && (
                  <Button size="small" onClick={() => onAllow(it)}>
                    Allow with a reason
                  </Button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Unclear({ shared, versionId }: { shared: Shared; versionId: string }) {
  if (shared.unclear.length === 0) return null;
  return (
    <section className="nx-stack" aria-label="Unclear points of the rubric">
      <h3>Unclear points of the rubric</h3>
      <p>
        In the same row, some experts found these points not met, and others did not. Clearer words
        help more than another round.
      </p>
      {shared.old_rubric && (
        <Notice tone="info">
          The rubric was changed after this round. A new round shows if it is clearer now.
        </Notice>
      )}
      <ul className="ds-points">
        {shared.unclear.map((it) => (
          <li key={it.point}>
            <span dir="auto">{it.text}</span>{' '}
            <span className="nx-hint">
              Seen differently in {formatNumber(it.split)} of {plural(it.named, 'row', 'rows')}{' '}
              where somebody found it not met.
            </span>{' '}
            {it.rows.map((rowId, index) => (
              <Fragment key={rowId}>
                {index > 0 && ', '}
                <Link to={`/datasets/versions/${versionId}?row=${rowId}`}>Example {index + 1}</Link>
              </Fragment>
            ))}
          </li>
        ))}
      </ul>
    </section>
  );
}

function Experts({ shared }: { shared: Shared }) {
  if (shared.experts.length === 0) return null;
  return (
    <div className="ds-scroll">
      <table className="ds-table">
        <caption className="nx-sr">How far each expert is</caption>
        <thead>
          <tr>
            <th scope="col">Expert</th>
            <th scope="col">Answered</th>
            <th scope="col">Still to do</th>
            <th scope="col">Until</th>
          </tr>
        </thead>
        <tbody>
          {shared.experts.map((it) => (
            <tr key={it.name}>
              <th scope="row">{it.name}</th>
              <td>{formatNumber(it.answered)}</td>
              <td>
                {formatNumber(it.open)}
                {it.late > 0 && `, ${formatNumber(it.late)} late`}
              </td>
              <td>{it.due_at ? formatDateTime(it.due_at) : '–'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Explained({ plan }: { plan: SharedPlan }) {
  return (
    <details>
      <summary>What the agreement means</summary>
      <div className="nx-stack">
        <p>
          The measure is called Krippendorff's alpha. It compares how often two experts gave
          different answers with how often that would happen by chance. 1 means that they always
          gave the same answer, and 0 that they agreed only as often as people who guess. Below 0
          they agreed even less often than that.
        </p>
        <p>
          It counts rows that all of their experts have judged, and only if a row is good as it is
          written. All rounds with the same rubric count together. A version can be frozen when each
          category here has at least {alphaOf(plan.minimum)}.
        </p>
      </div>
    </details>
  );
}

function Mine({ version }: { version: Version }) {
  const navigate = useNavigate();
  const mine = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/shared-review/tasks', {
          params: { path: { version_id: version.id } },
          signal,
        }),
      ),
    [version.id],
  );
  if (mine.status !== 'ready' || mine.data.tasks.length === 0) return null;
  const toDecide = mine.data.tasks.filter((it) => it.decides).length;
  const toJudge = mine.data.tasks.length - toDecide;
  return (
    <Notice
      tone="info"
      title={[
        toJudge > 0 && `${plural(toJudge, 'row waits', 'rows wait')} for your answer`,
        toDecide > 0 && `${plural(toDecide, 'row waits', 'rows wait')} for your decision`,
      ]
        .filter(Boolean)
        .join(', ')}
      action={
        <Button
          variant="primary"
          onClick={() => void navigate(`/datasets/versions/${version.id}/shared-review`)}
        >
          Go to these rows
        </Button>
      }
    >
      You see what the others said only when you decide about a row on which they disagree.
    </Notice>
  );
}

export function SharedReview({ version }: { version: Version }) {
  const [open, setOpen] = useState<'plan' | 'round' | null>(null);
  const [allowing, setAllowing] = useState<SharedCategory | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const action = useAction();
  const draft = version.state === 'draft';
  const state = useRequest(
    async (signal) => {
      const [view, shared] = await Promise.all([
        unwrap(
          engine.GET('/api/v1/datasets/shared-review/plan', {
            params: { query: { project_id: version.project_id, line_id: version.line_id } },
            signal,
          }),
        ),
        unwrap(
          engine.GET('/api/v1/datasets/versions/{version_id}/shared-review', {
            params: { path: { version_id: version.id } },
            signal,
          }),
        ),
      ]);
      return { view, shared };
    },
    [version.id],
  );
  const saved = () => {
    setOpen(null);
    setAllowing(null);
    state.reload();
  };
  const switchOff = () =>
    void action.run(async () => {
      await unwrap(
        engine.PUT('/api/v1/datasets/shared-review/plan', {
          body: { project_id: version.project_id, line_id: version.line_id, plan: null },
        }),
      );
      announce('The review by several experts is off.');
      saved();
    });
  return (
    <Card title="Several experts">
      <Load state={state} loadingLabel="Loading the review by several experts">
        {({ view, shared }) => {
          const { plan } = view;
          if (view.people.length === 0 && !plan) {
            return (
              <p>
                On a team server, several experts can judge the same rows without seeing each
                other's answers. This shows if the rubric is clear. Nobody else is known here.
              </p>
            );
          }
          if (open === 'plan') {
            return (
              <PlanForm
                version={version}
                view={view}
                onSaved={saved}
                onCancel={() => setOpen(null)}
              />
            );
          }
          if (!plan) {
            return (
              <div className="nx-stack">
                <p>
                  Several experts judge the same rows without seeing each other's answers. When they
                  disagree a lot, the rubric is not clear.
                </p>
                <div className="nx-row">
                  <Button onClick={() => setOpen('plan')}>Choose the experts</Button>
                </div>
              </div>
            );
          }
          return (
            <div className="nx-stack">
              {said && <Notice tone="good">{said}</Notice>}
              <Mine key={said} version={version} />
              {shared.categories.length === 0 ? (
                <p>This version has no row in a category of the plan.</p>
              ) : (
                <Categories shared={shared} canAllow={draft} onAllow={setAllowing} />
              )}
              {shared.without_plan.length > 0 && (
                <p className="nx-hint">
                  Without experts: {shared.without_plan.map(nameOf).join(', ')}
                </p>
              )}
              <Explained plan={plan} />
              <Unclear shared={shared} versionId={version.id} />
              <Experts shared={shared} />
              {action.problem && <ErrorState problem={action.problem} compact />}
              {open === 'round' ? (
                <RoundForm
                  version={version}
                  shared={shared}
                  onStarted={(text) => {
                    setSaid(text);
                    saved();
                  }}
                  onCancel={() => setOpen(null)}
                />
              ) : (
                draft && (
                  <div className="nx-row">
                    <Button
                      variant="primary"
                      blockedReason={
                        shared.categories.length === 0 ? 'No category of the plan has rows.' : null
                      }
                      onClick={() => setOpen('round')}
                    >
                      Start a round
                    </Button>
                    <Button onClick={() => setOpen('plan')}>Change the plan</Button>
                    <Button busy={action.busy} onClick={switchOff}>
                      Switch it off
                    </Button>
                  </div>
                )
              )}
              <p className="nx-hint">
                The plan is by {view.created_by}, {formatDateTime(view.created_at)}. It counts for
                every dataset of{' '}
                {version.line_id ? 'this model line' : 'this project that has no model line'}.
              </p>
              <Dialog
                open={allowing !== null}
                title={allowing ? `Allow “${nameOf(allowing.category)}”` : ''}
                onClose={() => setAllowing(null)}
              >
                {allowing && <PermitForm version={version} category={allowing} onDone={saved} />}
              </Dialog>
            </div>
          );
        }}
      </Load>
    </Card>
  );
}
