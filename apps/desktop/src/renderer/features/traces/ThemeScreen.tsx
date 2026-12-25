import {
  announce,
  Button,
  Card,
  Dialog,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  PageHeader,
  type Problem,
  RadioField,
  TextAreaField,
  TextField,
  toProblem,
  useCursorRows,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import { DoubtDialog } from './DoubtDialog';
import { FailureTable } from './FailureTable';
import {
  type Failure,
  joinTheme,
  loadTheme,
  loadThemeCases,
  type Plan,
  planTheme,
  renameTheme,
  splitTheme,
  type Theme,
  type ToDoubt,
} from './failures';
import { address, NoProject, projectOf } from './project';
import { type Chosen, RewriteDialog } from './RewriteForm';
import { ThemeList } from './ThemeList';
import { cases, nameOf, PLANS, percent, TrendLabel } from './themeWords';
import { useAssign } from './useAssign';
import './traces.css';

const MOST_FOR_A_TEACHER = 1000;

/** One theme: all of its cases, and what the owner wants to do about it. */
export function ThemeScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const themeId = props.params['themeId'] ?? '';
  const state = useRequest((signal) => loadTheme(themeId, signal), [themeId]);
  if (!projectId) return <NoProject />;
  return (
    <div className="nx-stack">
      <Load state={state} loadingLabel="Loading the theme">
        {(theme) => (
          <One key={theme.id} theme={theme} projectId={projectId} onChanged={state.reload} />
        )}
      </Load>
    </div>
  );
}

function One(props: { theme: Theme; projectId: string; onChanged: () => void }) {
  const { theme, projectId, onChanged } = props;
  const navigate = useNavigate();
  const can = useRights();
  const mayBuild = can('build', projectId);
  const [naming, setNaming] = useState(false);
  const [asking, setAsking] = useState<{ chosen: Chosen; count: number } | null>(null);
  const [doubting, setDoubting] = useState<{ which: ToDoubt; count: number | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function change(call: () => Promise<Theme>) {
    setBusy(true);
    setProblem(null);
    try {
      await call();
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    }
    setBusy(false);
  }

  const back = theme.parent_id
    ? address(`/themes/${theme.parent_id}`, projectId)
    : `${address('/themes', projectId)}&grouping=${theme.grouping_id}`;
  const askForAll = () =>
    setAsking({
      chosen: { theme_id: theme.id },
      count: Math.min(theme.size, MOST_FOR_A_TEACHER),
    });
  return (
    <>
      <PageHeader
        title={nameOf(theme)}
        trail={<Link to={back}>{theme.parent_id ? 'The whole theme' : 'What goes wrong'}</Link>}
        actions={
          mayBuild && (
            <>
              {theme.kind !== 'other' && <Button onClick={() => setNaming(true)}>Rename</Button>}
              {theme.can_split && (
                <Button busy={busy} onClick={() => void change(() => splitTheme(theme.id))}>
                  Split it
                </Button>
              )}
              {theme.is_split && (
                <Button busy={busy} onClick={() => void change(() => joinTheme(theme.id))}>
                  Put the parts together
                </Button>
              )}
              {theme.to_doubt > 0 && (
                <Button
                  onClick={() =>
                    setDoubting({ which: { theme_id: theme.id }, count: theme.to_doubt })
                  }
                >
                  The grader is wrong
                </Button>
              )}
            </>
          )
        }
      >
        {aboutKind(theme)}
      </PageHeader>
      {problem && <ErrorState problem={problem} compact />}
      {mayBuild && theme.kind !== 'other' && (
        <PlanCard theme={theme} projectId={projectId} onSaved={onChanged} onAsk={askForAll} />
      )}
      <FollowUpCard theme={theme} />
      {theme.parts.length > 0 && (
        <Card title="Its parts">
          <ThemeList themes={theme.parts} total={theme.size} projectId={projectId} />
        </Card>
      )}
      <Cases
        theme={theme}
        projectId={projectId}
        mayBuild={mayBuild}
        onAsk={(ids) => setAsking({ chosen: { trace_ids: ids }, count: ids.length })}
        onDoubt={(ids) => setDoubting({ which: { trace_ids: ids }, count: null })}
      />
      <Dialog open={naming} title="Rename the theme" onClose={() => setNaming(false)}>
        <NameForm
          theme={theme}
          onCancel={() => setNaming(false)}
          onSaved={() => {
            setNaming(false);
            onChanged();
          }}
        />
      </Dialog>
      <RewriteDialog
        open={asking !== null}
        projectId={projectId}
        chosen={asking?.chosen ?? { trace_ids: [] }}
        count={asking?.count ?? 0}
        onClose={() => setAsking(null)}
        onStarted={(run) => navigate(address(`/rewrites/${run.id}`, projectId))}
      />
      <DoubtDialog
        open={doubting !== null}
        projectId={projectId}
        which={doubting?.which ?? { trace_ids: [] }}
        count={doubting?.count ?? null}
        onClose={() => setDoubting(null)}
        onSent={() => {
          setDoubting(null);
          onChanged();
        }}
      />
    </>
  );
}

function aboutKind(theme: Theme): string {
  if (theme.kind === 'error') {
    return `${cases(theme.size)} without an answer. The reason is mostly in the setup, and training does not help.`;
  }
  if (theme.kind === 'other') {
    return `${cases(theme.size)} that fit into no theme.`;
  }
  return `${cases(theme.size)} whose questions mean nearly the same. The app can be wrong about some of them.`;
}

function NameForm(props: { theme: Theme; onSaved: () => void; onCancel: () => void }) {
  const { theme, onSaved, onCancel } = props;
  const form = useForm({
    initial: { name: theme.is_renamed ? theme.name : '' },
    onSubmit: async ({ name }) => {
      await renameTheme(theme.id, name);
      announce('The name was saved.');
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save the name" onCancel={onCancel}>
      <TextField
        label="Name"
        optional
        maxLength={100}
        hint="Without one, the theme has the name that the app made of its questions."
        {...form.field('name')}
      />
    </Form>
  );
}

const HINTS: Record<Plan, string> = {
  data: 'The model learns from better answers to these requests.',
  prompt: 'The agent gets other instructions. You change them where the agent is built.',
  ignore: 'It is no failure, or not worth the work.',
};

function PlanCard(props: {
  theme: Theme;
  projectId: string;
  onSaved: () => void;
  onAsk: () => void;
}) {
  const { theme, projectId, onSaved, onAsk } = props;
  const form = useForm<{ plan: Plan | ''; note: string }>({
    initial: { plan: theme.plan ?? '', note: theme.note ?? '' },
    validate: ({ plan }) => ({ plan: plan ? null : 'Choose what to do.' }),
    onSubmit: async ({ plan, note }) => {
      await planTheme(theme.id, plan || null, note);
      announce('Your choice was saved.');
      onSaved();
    },
  });
  return (
    <Card title="What to do about it">
      {theme.plan === 'data' && theme.kind !== 'error' && (
        <Notice
          tone="info"
          title="Next: better answers"
          action={<Button onClick={onAsk}>Ask a teacher</Button>}
        >
          Let a teacher write them, or open a case below and write one yourself. They wait in the{' '}
          <Link to={address('/review', projectId)}>review</Link> until a person accepts them.
        </Notice>
      )}
      {theme.plan === 'prompt' && (
        <Notice tone="info" title="Next: other instructions for the agent">
          Change them where the agent is built. Some days later, let the app count again whether
          this theme got smaller.
        </Notice>
      )}
      <Form form={form} submitLabel="Save">
        <RadioField
          label="How to fix it"
          value={form.values.plan}
          onChange={(plan) => form.set('plan', plan)}
          error={form.errors.plan ?? null}
          options={(Object.keys(PLANS) as Plan[]).map((value) => ({
            value,
            label: PLANS[value],
            hint: HINTS[value],
          }))}
        />
        <TextAreaField label="Note" optional maxLength={1000} rows={2} {...form.field('note')} />
      </Form>
      {theme.planned_by && theme.planned_at && (
        <p className="nx-hint">
          {theme.planned_by} chose this on {formatDateTime(theme.planned_at)}.
        </p>
      )}
    </Card>
  );
}

function FollowUpCard({ theme }: { theme: Theme }) {
  const { follow_up: found } = theme;
  if (!found || found.later.length === 0) return null;
  const of = theme.kind === 'error' ? 'Requests' : 'Judged answers';
  return (
    <Card title="Did it get smaller?">
      <div className="traces-scroll">
        <table className="traces-numbers">
          <thead>
            <tr>
              <td />
              <th scope="col">In this theme</th>
              <th scope="col">{of}</th>
              <th scope="col">Share</th>
              <th scope="col">Since then</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row">Before</th>
              <td>{formatNumber(found.cases)}</td>
              <td>{formatNumber(found.out_of)}</td>
              <td>{percent(found.cases, found.out_of)}</td>
              <td />
            </tr>
            {found.later.map((it) => (
              <tr key={it.version_id ?? it.name}>
                <th scope="row" dir="auto">
                  {it.name || 'Not known'}
                  {it.is_new ? ' (new)' : ''}
                </th>
                <td>{formatNumber(it.cases)}</td>
                <td>{formatNumber(it.out_of)}</td>
                <td>{percent(it.cases, it.out_of)}</td>
                <td>
                  <TrendLabel trend={it.trend} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="nx-hint">
        The app sorts the failures before and since then by the same rule, so the first number can
        differ from the {cases(theme.size)} below. It says “smaller” or “larger” only when chance is
        an unlikely reason.
      </p>
    </Card>
  );
}

function Cases(props: {
  theme: Theme;
  projectId: string;
  mayBuild: boolean;
  onAsk: (traceIds: string[]) => void;
  onDoubt: (traceIds: string[]) => void;
}) {
  const { theme, projectId, mayBuild, onAsk, onDoubt } = props;
  /** The conversation of each row that was shown, because a use is given to all of it. */
  const caseOf = useRef(new Map<string, string>());
  const rows = useCursorRows<Failure>(
    async (at) => {
      const page = await loadThemeCases(theme.id, at);
      for (const row of page.items) caseOf.current.set(row.id, row.case_id);
      return page;
    },
    [theme.id, theme.to_doubt],
  );
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const assign = useAssign(
    projectId,
    () => ({ case_ids: [...new Set([...selected].flatMap((id) => caseOf.current.get(id) ?? []))] }),
    () => {
      setSelected(new Set());
      rows.reload();
    },
  );
  return (
    <>
      {assign.problem && <ErrorState problem={assign.problem} compact />}
      {assign.said && <Notice tone="good" title={assign.said} />}
      <FailureTable
        label={`All ${cases(theme.size)}`}
        projectId={projectId}
        rows={rows}
        {...(mayBuild
          ? {
              selected,
              onSelectedChange: setSelected,
              selectionActions: (
                <>
                  {assign.buttons('small')}
                  <Button size="small" onClick={() => onAsk([...selected])}>
                    Ask a teacher
                  </Button>
                  {theme.to_doubt > 0 && (
                    <Button size="small" onClick={() => onDoubt([...selected])}>
                      The grader is wrong
                    </Button>
                  )}
                </>
              ),
            }
          : {})}
      />
    </>
  );
}
