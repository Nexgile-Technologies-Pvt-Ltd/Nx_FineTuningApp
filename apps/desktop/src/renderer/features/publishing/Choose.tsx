/** The two steps before anything leaves the computer: what goes along, and where to. */
import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  Form,
  formatBytes,
  Load,
  Notice,
  plural,
  RadioField,
  SelectField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { loadProjects, loadServers, makePlan, type Plan, send } from './requests';
import { partWords } from './words';

export function ChooseContent(props: { versionId: string; onPlan: (plan: Plan) => void }) {
  const form = useForm<{ rows: 'with' | 'without' }>({
    initial: { rows: 'with' },
    onSubmit: async ({ rows }) => props.onPlan(await makePlan(props.versionId, rows === 'with')),
  });
  return (
    <Card title="What may leave this computer?">
      <Form form={form} submitLabel="List what would be sent">
        <RadioField
          label="Training rows and test cases"
          options={[
            {
              value: 'with',
              label: 'Send them along',
              hint: 'They hold texts from your documents. The team can check and train the model again with them.',
            },
            {
              value: 'without',
              label: 'Keep them on this computer',
              hint: 'The server shows that the trail of the version ends on your computer.',
            },
          ]}
          {...form.field('rows')}
        />
        <p>
          The source documents themselves always stay here. Nothing is sent before you have seen the
          list.
        </p>
      </Form>
    </Card>
  );
}

type Part = Plan['parts'][number];

const COLUMNS: Column<Part>[] = [
  { id: 'what', header: 'What', minWidth: 16, grow: 2, cell: (one) => partWords(one) },
  {
    id: 'files',
    header: 'Files',
    minWidth: 6,
    align: 'end',
    cell: (one) => one.files.toLocaleString(),
  },
  {
    id: 'size',
    header: 'Size',
    minWidth: 7,
    align: 'end',
    cell: (one) => formatBytes(Number(one.size_bytes)),
  },
];

export function ChoosePlace(props: { plan: Plan; onChange: () => void; onSent: () => void }) {
  const { plan, onChange, onSent } = props;
  const servers = useRequest(loadServers, []);
  const size = formatBytes(Number(plan.size_bytes));
  return (
    <Card
      title={`What would be sent: ${size}`}
      actions={<Button onClick={onChange}>Change</Button>}
    >
      <DataTable
        label="What would be sent"
        layout="fit"
        columns={COLUMNS}
        rows={plan.parts}
        rowId={(one) => `${one.kind} ${one.name}`}
      />
      <p>
        {plan.decisions > 0
          ? `Also ${plural(plan.decisions, 'decision', 'decisions')} from this computer, with names and reasons. The server marks them as not official.`
          : 'Nobody has decided about this version on this computer, so no decision goes along.'}{' '}
        The server also learns the name of this computer and who you are.
      </p>
      {plan.left_out.length > 0 && (
        <Notice tone="info" title="This stays on your computer">
          <ul>
            {plan.left_out.map((one) => (
              <li key={one.what}>
                <strong dir="auto">{one.what}</strong>: {one.reason}
              </li>
            ))}
          </ul>
        </Notice>
      )}
      <Load
        state={servers}
        loadingLabel="Looking for your team servers"
        isEmpty={(all) => all.length === 0}
        whenEmpty={
          <EmptyState
            title="No team server yet"
            action={<Link to="/desktop/workspaces">Add a team server</Link>}
          >
            Your admin has the address of the server.
          </EmptyState>
        }
      >
        {(all) => <Place plan={plan} servers={all} size={size} onSent={onSent} />}
      </Load>
    </Card>
  );
}

type Server = Awaited<ReturnType<typeof loadServers>>[number];

function Place(props: {
  plan: Plan;
  servers: readonly Server[];
  size: string;
  onSent: () => void;
}) {
  const { plan, servers, size, onSent } = props;
  const signedIn = servers.filter((one) => one.is_signed_in);
  const only = signedIn.length === 1 ? signedIn[0] : undefined;
  /** Belongs to this list, so that two presses send it once. */
  const [key] = useState(() => crypto.randomUUID());
  const form = useForm({
    initial: { server: only?.id ?? '', project: '' },
    validate: (values) => ({
      server: values.server ? null : 'Choose a team server.',
      project: values.project ? null : 'Choose the project on the server.',
    }),
    onSubmit: async (values) => {
      const place = projects.status === 'ready' && projects.data?.find(isChosen(values.project));
      if (!place) return;
      await send({ export_id: plan.export_id, server_id: values.server, place, key });
      announce('The version is on its way.');
      onSent();
    },
  });
  const { server } = form.values;
  const projects = useRequest(
    async (signal) => (server ? await loadProjects(server, signal) : null),
    [server],
  );
  const name = servers.find((one) => one.id === server)?.name;
  return (
    <Form form={form} submitLabel={name ? `Send ${size} to ${name}` : `Send ${size}`}>
      <SelectField
        label="Team server"
        placeholder="Choose a team server"
        options={servers.map((one) => ({
          value: one.id,
          label: one.name,
          ...(one.is_signed_in ? {} : { blockedReason: 'sign in first' }),
        }))}
        {...form.field('server')}
        onChange={(id) => {
          form.set('server', id);
          form.set('project', '');
        }}
      />
      {signedIn.length < servers.length && (
        <p>
          <Link to="/desktop/workspaces">Sign in to a team server</Link>
        </p>
      )}
      {server && (
        <Load
          state={projects}
          loadingLabel="Asking the server for your projects"
          isEmpty={(all) => all?.length === 0}
          whenEmpty={
            <EmptyState title="You may not build in any project there">
              Ask an admin of the server for the role Builder in a project.
            </EmptyState>
          }
        >
          {(all) =>
            all && (
              <SelectField
                label="Project on the server"
                hint="The version goes to the model line there that belongs to this one, or to a new line."
                placeholder="Choose a project"
                options={all.map((one) => ({
                  value: one.id,
                  label: one.business_unit ? `${one.name} (${one.business_unit})` : one.name,
                }))}
                {...form.field('project')}
              />
            )
          }
        </Load>
      )}
    </Form>
  );
}

const isChosen = (id: string) => (one: { id: string }) => one.id === id;
