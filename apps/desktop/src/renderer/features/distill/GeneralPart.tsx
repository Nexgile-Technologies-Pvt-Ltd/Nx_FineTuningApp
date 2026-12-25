/** What a student forgot besides its task, and whether a repair won it back (DST-12). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  ErrorState,
  JobStatusLabel,
  Notice,
  StatusLabel,
} from '@nexgile/ui';
import type { ReactNode } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { useFirstOpenPath } from '../../app/open-paths';
import {
  type General,
  placeOf,
  type RepairReport,
  type ReportView,
  type Run,
  useAction,
} from './data';
import { passed } from './reportChart';

type Stages = RepairReport['task'];
type Difference = NonNullable<Stages['repair_did']>;

const WHEN = {
  before_tuning: 'Before any tuning',
  distilled: 'After the distillation',
  repaired: 'After the repair',
} as const;
type When = keyof typeof WHEN;
const TIMES = Object.keys(WHEN) as When[];

const CHANGE: Record<Difference, [tone: 'good' | 'warn' | 'quiet', text: string]> = {
  better: ['good', 'Clearly better'],
  worse: ['warn', 'Clearly worse'],
  no_clear_difference: ['quiet', 'No clear change'],
  not_enough_cases: ['quiet', 'Too few cases to tell'],
  not_comparable: ['quiet', 'Not comparable'],
};

function Change({ is }: { is: Difference | null | undefined }) {
  if (!is) return null;
  const [tone, text] = CHANGE[is];
  return <StatusLabel tone={tone}>{text}</StatusLabel>;
}

/** One row for each part of a test, and a column for each point in time that has a result. */
function StagesTable(props: { label: string; first: string; rows: readonly Stages[] }) {
  const { label, first, rows } = props;
  const times = TIMES.filter((when) => rows.some((row) => row.scores[when]));
  const isRepaired = times.includes('repaired');
  const last = isRepaired ? 'repaired' : 'distilled';
  const columns: Column<Stages>[] = [
    {
      id: 'name',
      header: first,
      minWidth: 9,
      grow: 2,
      cell: (it) => it.name ?? <strong>All together</strong>,
    },
    ...times.map(
      (when): Column<Stages> => ({
        id: when,
        header: WHEN[when],
        minWidth: 9,
        cell: (it) => {
          const score = it.scores[when];
          return score ? passed(score) : 'not tested';
        },
      }),
    ),
    ...(isRepaired
      ? [
          {
            id: 'repair',
            header: 'What the repair did',
            minWidth: 9,
            cell: (it: Stages) => <Change is={it.repair_did} />,
          },
        ]
      : []),
    {
      id: 'since',
      header: 'Now against before any tuning',
      minWidth: 9,
      cell: (it) => <Change is={it.since_tuning[last]} />,
    },
  ];
  return (
    <DataTable
      label={label}
      layout="fit"
      columns={columns}
      rows={rows}
      rowId={(it) => it.name ?? ''}
    />
  );
}

function TestRuns({ ids, about }: { ids: General['test_run_ids']; about: string }) {
  const evaluation = useFirstOpenPath()('/evaluation');
  const there = TIMES.filter((when) => ids[when]);
  if (evaluation === null || there.length === 0) return null;
  return (
    <p>
      {about}{' '}
      {there.map((when, index) => (
        <span key={when}>
          {index > 0 && ', '}
          <Link to={`${evaluation}/runs/${ids[when]}`}>{WHEN[when].toLowerCase()}</Link>
        </span>
      ))}
    </p>
  );
}

/** `said` stands above it already. */
function Skills({ general, said }: { general: General; said?: string }) {
  const { whole, skills } = general;
  return (
    <>
      {general.state === 'working' && general.reason !== said && (
        <Notice tone="info">{general.reason}</Notice>
      )}
      {(general.state === 'not_done' || general.state === 'not_possible') && (
        <Notice tone="warn" title={general.reason ?? general.headline}>
          {general.next_step}
        </Notice>
      )}
      {whole && <StagesTable label="General skills" first="Skill" rows={[whole, ...skills]} />}
      {general.notes.map((note) => (
        <Notice key={note} tone="info">
          {note}
        </Notice>
      ))}
      <TestRuns ids={general.test_run_ids} about="Open the answers in general skills:" />
    </>
  );
}

/** After a distillation: did the student forget something, and the way to win it back. */
export function GeneralPart({ run, view }: { run: Run; view: ReportView }) {
  const { general, repairs } = view;
  const navigate = useNavigate();
  if (general === null && repairs.length === 0) return null;
  const repair = `/distill/new?${placeOf(run.project_id, run.line_id)}&repairs=${run.id}`;
  return (
    <Card title="General skills">
      <div className="nx-stack">
        {general?.whole && (
          <Notice tone={general.is_lost ? 'warn' : 'good'} title={general.headline}>
            {general.is_lost
              ? 'A repair can win them back: the model from before any tuning teaches general prompts, and the student sees the rows of its task again.'
              : null}
          </Notice>
        )}
        {general && <Skills general={general} />}
        {view.can_repair && (
          <div className="ds-actions">
            <Button
              variant={general?.is_lost ? 'primary' : 'secondary'}
              onClick={() => void navigate(repair)}
            >
              Win back general skills
            </Button>
          </div>
        )}
        {repairs.length > 0 && (
          <section aria-label="Repairs" className="nx-stack">
            <h3>Repairs of this student</h3>
            <ul className="ds-prompts">
              {repairs.map((one) => (
                <li key={one.id}>
                  <div className="ds-actions">
                    <Link to={`/distill/runs/${one.id}`}>{one.name}</Link>
                    <JobStatusLabel state={one.state} />
                  </div>
                  {one.headline && <div className="nx-hint">{one.headline}</div>}
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
    </Card>
  );
}

const TONES: Record<NonNullable<RepairReport['verdict']>, 'good' | 'warn' | 'bad'> = {
  incomplete: 'warn',
  rules_not_passed: 'bad',
  task_worse: 'warn',
  not_won_back: 'warn',
  partly_won_back: 'warn',
  won_back: 'good',
};

/** The end of a repair: its task and general skills, before and after. A person chooses. */
export function RepairPart(props: { run: Run; report: RepairReport; onChanged: () => void }) {
  const { run, report, onChanged } = props;
  const again = useAction();
  const registry = useFirstOpenPath()('/registry');
  const versions = TIMES.filter((when) => report.versions[when]);
  return (
    <Card title="Result">
      <div className="nx-stack">
        <Notice
          tone={report.verdict === null ? 'info' : TONES[report.verdict]}
          title={report.headline}
        >
          {report.next_step}
        </Notice>
        {report.detail && <p>{report.detail}</p>}
        <Link to={`/distill/runs/${report.first_run_id}`}>Open the first distillation</Link>
        {again.problem && <ErrorState problem={again.problem} compact />}
        {run.state === 'paused' && (
          <div className="ds-actions">
            <Button
              variant="primary"
              icon="refresh"
              busy={again.busy}
              onClick={() =>
                void again.run(async () => {
                  await unwrap(
                    engine.POST('/api/v1/distill/runs/{run_id}/go-on', {
                      params: { path: { run_id: run.id } },
                      body: {},
                    }),
                  );
                  onChanged();
                })
              }
            >
              Test the student again
            </Button>
          </div>
        )}
        <Part title="Its task">
          <StagesTable
            label="The task before and after the repair"
            first="Category"
            rows={[report.task, ...report.categories]}
          />
          <p className="nx-hint">
            All of them answered the same {report.test_set_name}, version {report.test_set_version}.
          </p>
          <Rules report={report} />
          <TestRuns ids={report.test_run_ids} about="Open the answers to the task:" />
        </Part>
        <Part title="General skills">
          <Skills general={report.general} said={report.headline} />
        </Part>
        {registry !== null && versions.length > 0 && (
          <p>
            Open the version in the model registry:{' '}
            {versions.map((when, index) => (
              <span key={when}>
                {index > 0 && ', '}
                <Link to={`${registry}/versions/${report.versions[when]}`}>
                  {WHEN[when].toLowerCase()}
                </Link>
              </span>
            ))}
          </p>
        )}
      </div>
    </Card>
  );
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="nx-stack">
      <h3>{title}</h3>
      {children}
    </section>
  );
}

/** Whether each version passes the rules of its line on this test. */
function Rules({ report }: { report: RepairReport }) {
  return (
    <ul className="ds-prompts" aria-label="Rules of the model line">
      {TIMES.map((when) => {
        const rules = report.rules[when];
        return (
          rules && (
            <li key={when}>
              <div className="ds-actions">
                <strong>{WHEN[when]}</strong>
                <StatusLabel tone={rules.passed ? 'good' : 'bad'}>
                  {rules.passed ? 'Passes the rules of the line' : 'Does not pass the rules'}
                </StatusLabel>
              </div>
              <div className="nx-hint">{rules.summary}</div>
            </li>
          )
        );
      })}
    </ul>
  );
}
