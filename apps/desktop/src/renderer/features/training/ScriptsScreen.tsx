/** Custom training scripts of a project (TRN-16): the packages, their known holes and the rule. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  CodeView,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  FileDrop,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  PageHeader,
  plural,
  SelectField,
  StatusLabel,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useAction } from './data';
import './training.css';

type Script = Schemas['ScriptView'];
type Rule = Schemas['ScriptRuleView'];
type Hole = Schemas['HoleView'];
type BlockFrom = Rule['block_from'];

/** The engine refuses more. Wheels make a package large. */
const MAX_PACKAGE = 8 * 1024 ** 3;

const LEVEL_WORDS: Record<Hole['level'], string> = {
  low: 'Low',
  moderate: 'Moderate',
  high: 'High',
  critical: 'Critical',
  not_rated: 'Not rated yet',
};

const BLOCK_WORDS: Record<BlockFrom, string> = {
  low: 'Every known hole',
  moderate: 'Moderate holes and worse',
  high: 'High and critical holes',
  critical: 'Critical holes only',
  never: 'None: holes are only shown',
};

export function ScriptsScreen(props: ScreenProps) {
  const projectId = props.projectId ?? props.query.get('project');
  if (projectId === null)
    return (
      <EmptyState title="No project is open">
        Custom scripts belong to a project. Open a project first.
      </EmptyState>
    );
  return <Scripts projectId={projectId} />;
}

function Scripts({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState<Script | null>(null);
  const [changing, setChanging] = useState(false);
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/projects/{project_id}/scripts', {
          params: { path: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Custom training scripts"
        actions={
          <Button icon="settings" onClick={() => setChanging(true)}>
            Change the rule
          </Button>
        }
      >
        Your own training code, on the same GPUs, with the same limits and records as other runs. A
        script runs closed off: without network, without the files of other projects, and without
        the secrets and the database of the app. Its result is taken only as safetensors, and it
        goes through the same checks before it is used.
      </PageHeader>
      <Load state={found} loadingLabel="Loading the scripts">
        {({ scripts, rule }) => (
          <>
            <RuleCard rule={rule} />
            <AddPackage projectId={projectId} onAdded={found.reload} />
            <ScriptTable scripts={scripts} onOpen={setOpen} />
            <Dialog
              open={changing}
              title="Rule for custom scripts"
              onClose={() => setChanging(false)}
            >
              <RuleForm
                rule={rule}
                onDone={() => {
                  setChanging(false);
                  found.reload();
                }}
                onCancel={() => setChanging(false)}
              />
            </Dialog>
          </>
        )}
      </Load>
      <Dialog
        open={open !== null}
        title={open ? open.name : 'Script'}
        size="large"
        onClose={() => setOpen(null)}
      >
        {open && (
          <ScriptDetail
            script={open}
            onChanged={(script) => {
              setOpen(script);
              found.reload();
            }}
            onRemoved={() => {
              setOpen(null);
              found.reload();
            }}
          />
        )}
      </Dialog>
    </div>
  );
}

function RuleCard({ rule }: { rule: Rule }) {
  return (
    <Card title="Rule of the admin">
      {!rule.allowed && (
        <Notice tone="warn" title="Custom scripts are turned off in this workspace.">
          An admin can turn them on with “Change the rule”.
        </Notice>
      )}
      <KeyValueList
        items={[
          { label: 'Custom scripts', value: rule.allowed ? 'Allowed' : 'Turned off' },
          { label: 'GPUs for one script', value: `Up to ${rule.max_gpus}` },
          { label: 'Known holes that block a script', value: BLOCK_WORDS[rule.block_from] },
          {
            label: 'Dependencies that could not be checked',
            value: rule.block_unchecked ? 'Block the script' : 'Allowed',
          },
          {
            label: 'Changed',
            value: rule.changed_at
              ? `${formatDateTime(rule.changed_at)} by ${rule.changed_by ?? 'unknown'}`
              : 'Never: these are the first settings',
          },
        ]}
      />
    </Card>
  );
}

function RuleForm(props: { rule: Rule; onDone: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: {
      allowed: props.rule.allowed,
      max_gpus: String(props.rule.max_gpus),
      block_from: props.rule.block_from,
      block_unchecked: props.rule.block_unchecked,
    },
    validate: ({ max_gpus }) => {
      const gpus = Number(max_gpus);
      return {
        max_gpus:
          Number.isInteger(gpus) && gpus >= 1 && gpus <= 8
            ? null
            : 'Give a whole number from 1 to 8.',
      };
    },
    onSubmit: async (values) => {
      await unwrap(
        engine.PUT('/api/v1/training/script-rule', {
          body: { ...values, max_gpus: Number(values.max_gpus) },
        }),
      );
      props.onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Save the rule" onCancel={props.onCancel}>
      <p className="nx-hint">Only an admin may change it. It holds for every project.</p>
      <CheckboxField label="Allow custom scripts" {...form.check('allowed')} />
      <NumberField label="Most GPUs for one script" unit="GPUs" {...form.field('max_gpus')} />
      <SelectField
        label="Known holes that block a script"
        hint="Holes that nobody has rated yet count as critical."
        options={(Object.keys(BLOCK_WORDS) as BlockFrom[]).map((value) => ({
          value,
          label: BLOCK_WORDS[value],
        }))}
        {...form.field('block_from')}
      />
      <CheckboxField
        label="Block a script whose dependencies could not be checked"
        hint="For example when the app cannot reach the database of holes (api.osv.dev)."
        {...form.check('block_unchecked')}
      />
    </Form>
  );
}

function AddPackage({ projectId, onAdded }: { projectId: string; onAdded: () => void }) {
  const action = useAction();
  const [added, setAdded] = useState<Script | null>(null);
  return (
    <Card title="Add a script">
      <p>
        A package is a ZIP file with <code>nx_script.toml</code> at its top (the name, the entry
        point, the GPUs it needs), your Python files, and the wheels of its dependencies. The script
        gets the rows and the base model through <code>import nx_script</code>. The app checks the
        dependencies for known security holes as soon as the package is added.
      </p>
      <FileDrop
        label="Package of a script"
        accept={['.zip']}
        maxBytes={MAX_PACKAGE}
        multiple={false}
        blockedReason={action.busy ? 'The package is being checked.' : null}
        onFiles={([file]) => {
          if (!file) return;
          setAdded(null);
          void action.run(async () => {
            const script = await unwrap(
              engine.POST('/api/v1/training/projects/{project_id}/scripts', {
                params: { path: { project_id: projectId } },
                // The type says `string` for bytes. The body goes out as it is.
                body: file as unknown as string,
                bodySerializer: (body) => body,
                headers: { 'Content-Type': 'application/octet-stream' },
              }),
            );
            setAdded(script);
            onAdded();
          });
        }}
      />
      <div aria-live="polite">
        {action.busy && <p>The package is being checked…</p>}
        {added && (
          <Notice tone="good" title={`“${added.name}” was added.`}>
            {added.problems.length === 0
              ? 'It may run now.'
              : `It cannot run yet: ${added.problems[0]?.detail ?? ''}`}
          </Notice>
        )}
      </div>
      {action.problem && <ErrorState problem={action.problem} compact />}
    </Card>
  );
}

function worst(holes: readonly Hole[]): string {
  if (holes.length === 0) return 'None known';
  const order: Hole['level'][] = ['not_rated', 'critical', 'high', 'moderate', 'low'];
  const top = order.find((level) => holes.some((hole) => hole.level === level)) ?? 'low';
  return `${plural(holes.length, 'hole', 'holes')}, the worst: ${LEVEL_WORDS[top].toLowerCase()}`;
}

function ScriptState({ script }: { script: Script }) {
  const problem = script.problems[0];
  if (!problem) return <StatusLabel tone="good">May run</StatusLabel>;
  return <StatusLabel tone="bad">Blocked</StatusLabel>;
}

function ScriptTable(props: { scripts: readonly Script[]; onOpen: (script: Script) => void }) {
  if (props.scripts.length === 0)
    return (
      <EmptyState title="This project has no custom scripts">
        Add a package above. Most training needs none: the app's own training covers fine-tuning
        with adapters, whole models and preference tuning.
      </EmptyState>
    );
  const columns: ReadonlyArray<Column<Script>> = [
    {
      id: 'name',
      header: 'Script',
      minWidth: 14,
      grow: 3,
      cell: (it) => <span dir="auto">{it.name}</span>,
    },
    { id: 'gpus', header: 'GPUs', cell: (it) => String(it.gpus), align: 'end', minWidth: 4 },
    {
      id: 'wheels',
      header: 'Dependencies',
      cell: (it) => plural(it.wheels.length, 'wheel', 'wheels'),
      minWidth: 8,
    },
    {
      id: 'holes',
      header: 'Known holes',
      cell: (it) =>
        it.checked_at === null && it.wheels.length > 0 ? 'Not checked' : worst(it.holes),
      minWidth: 12,
      grow: 2,
    },
    { id: 'state', header: 'State', cell: (it) => <ScriptState script={it} />, minWidth: 8 },
    { id: 'added', header: 'Added', cell: (it) => formatDateTime(it.added_at), minWidth: 9 },
  ];
  return (
    <DataTable
      label="Custom scripts"
      columns={columns}
      rows={props.scripts}
      rowId={(it) => it.id}
      onOpenRow={props.onOpen}
    />
  );
}

function ScriptDetail(props: {
  script: Script;
  onChanged: (script: Script) => void;
  onRemoved: () => void;
}) {
  const { script } = props;
  const action = useAction();
  const [removing, setRemoving] = useState(false);
  const path = { params: { path: { script_id: script.id } } };
  return (
    <div className="nx-stack">
      {script.problems.map((problem) => (
        <Notice key={problem.code} tone="bad" title="It cannot run now.">
          {problem.detail} {problem.next_step}
        </Notice>
      ))}
      <KeyValueList
        items={[
          { label: 'Entry point', value: <code>{script.entry}</code> },
          { label: 'GPUs', value: String(script.gpus) },
          {
            label: 'Ends when it reports nothing for',
            value: plural(script.silence_minutes, 'minute', 'minutes'),
          },
          {
            label: 'Checked for known holes',
            value: script.checked_at
              ? formatDateTime(script.checked_at)
              : script.wheels.length === 0
                ? 'Nothing to check: it has no dependencies of its own'
                : 'Not yet',
          },
          { label: 'Added', value: `${formatDateTime(script.added_at)} by ${script.added_by}` },
          { label: 'Digest', value: <code>{script.digest}</code> },
        ]}
      />
      {script.check_problem && (
        <Notice tone="warn" title="The last check could not be done.">
          {script.check_problem}
        </Notice>
      )}
      <h3>Dependencies</h3>
      {script.wheels.length === 0 ? (
        <p className="nx-hint">Only the libraries of the app's own training.</p>
      ) : (
        <ul>
          {script.wheels.map((wheel) => (
            <li key={wheel.name}>
              {wheel.name} {wheel.version}
            </li>
          ))}
        </ul>
      )}
      <h3>Known security holes</h3>
      {script.holes.length === 0 ? (
        <p className="nx-hint">None known.</p>
      ) : (
        <DataTable
          label="Known security holes"
          rows={script.holes}
          rowId={(it) => `${it.package}-${it.id}`}
          columns={[
            {
              id: 'package',
              header: 'Dependency',
              cell: (it) => `${it.package} ${it.version}`,
              minWidth: 10,
            },
            { id: 'id', header: 'Hole', cell: (it) => it.id, minWidth: 10 },
            { id: 'level', header: 'Level', cell: (it) => LEVEL_WORDS[it.level], minWidth: 7 },
            {
              id: 'fixed',
              header: 'Fixed in',
              cell: (it) => (it.fixed_in.length ? it.fixed_in.join(', ') : 'No fix yet'),
              minWidth: 7,
            },
            {
              id: 'summary',
              header: 'What it is',
              cell: (it) => <span dir="auto">{it.summary}</span>,
              minWidth: 14,
              grow: 3,
            },
          ]}
        />
      )}
      <h3>In a run file</h3>
      <p className="nx-hint">
        Add these lines to a run file with one stage, then start it with “Start from a run file” on
        the Training page. The stage names the data, and its settings reach the script.
      </p>
      <CodeView label="Lines for a run file" text={script.run_file_lines} />
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        <Button
          icon="refresh"
          busy={action.busy}
          onClick={() =>
            void action.run(async () =>
              props.onChanged(
                await unwrap(engine.POST('/api/v1/training/scripts/{script_id}/check', path)),
              ),
            )
          }
        >
          Check for holes again
        </Button>
        <Button icon="trash" onClick={() => setRemoving(true)}>
          Remove
        </Button>
      </div>
      <Dialog
        open={removing}
        title={`Remove “${script.name}”?`}
        size="small"
        onClose={() => setRemoving(false)}
        footer={
          <>
            <Button onClick={() => setRemoving(false)}>Keep it</Button>
            <Button
              variant="danger"
              busy={action.busy}
              onClick={() =>
                void action.run(async () => {
                  await unwrap(engine.DELETE('/api/v1/training/scripts/{script_id}', path));
                  setRemoving(false);
                  props.onRemoved();
                })
              }
            >
              Remove
            </Button>
          </>
        }
      >
        Runs that used it keep their own copy. To use it again later, add the package again.
      </Dialog>
    </div>
  );
}
