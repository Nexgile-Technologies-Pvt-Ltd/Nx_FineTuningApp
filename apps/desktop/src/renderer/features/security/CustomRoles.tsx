/** Roles that an admin makes from the rights of the app, and the labels of projects that they look at. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  Load,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

type CustomRole = Schemas['CustomRoleView'];
type Right = Schemas['Right'];
type RightWords = Schemas['RightView'];
type Labels = Schemas['ProjectLabels'];
type Doing = { what: 'add' } | { what: 'change' | 'remove'; role: CustomRole };

const listOf = (text: string): string[] =>
  text
    .split(',')
    .map((one) => one.trim())
    .filter(Boolean);

export function CustomRoles() {
  const found = useRequest(async (signal) => {
    const [roles, words] = await Promise.all([
      unwrap(engine.GET('/api/v1/security/custom-roles', { signal })),
      unwrap(engine.GET('/api/v1/security/roles', { signal })),
    ]);
    return { roles, rights: words.rights };
  }, []);
  const [doing, setDoing] = useState<Doing | null>(null);
  const close = () => setDoing(null);
  const saved = () => {
    close();
    found.reload();
  };
  const chosen = doing && 'role' in doing ? doing.role : null;
  return (
    <>
      <Card
        title="Custom roles"
        actions={
          <Button icon="add" onClick={() => setDoing({ what: 'add' })}>
            Make a role
          </Button>
        }
      >
        <Load state={found} loadingLabel="Loading the custom roles">
          {({ roles, rights }) => (
            <div className="nx-stack">
              <DataTable
                label="Custom roles"
                layout="fit"
                rows={roles}
                rowId={(row) => row.id}
                columns={[
                  { id: 'title', header: 'Name', cell: (row) => row.title, minWidth: 9 },
                  {
                    id: 'rights',
                    header: 'May do',
                    cell: (row) => wordsOf(row, rights),
                    minWidth: 16,
                    grow: 3,
                  },
                  { id: 'limits', header: 'Only', cell: limitsOf, minWidth: 12, grow: 2 },
                  {
                    id: 'change',
                    header: 'Change',
                    cell: (row) => (
                      <div className="nx-row">
                        <Button
                          size="small"
                          aria-label={`Change “${row.title}”`}
                          onClick={() => setDoing({ what: 'change', role: row })}
                        >
                          Change
                        </Button>
                        <Button
                          size="small"
                          aria-label={`Remove “${row.title}”`}
                          onClick={() => setDoing({ what: 'remove', role: row })}
                        >
                          Remove
                        </Button>
                      </div>
                    ),
                    minWidth: 11,
                  },
                ]}
                whenEmpty={
                  <EmptyState title="No custom role">
                    Admin, Builder, Approver and Viewer are enough for most companies. Make a role
                    only when you have to split duties further, or limit them to some projects.
                  </EmptyState>
                }
              />
              <Dialog
                open={doing?.what === 'add' || doing?.what === 'change'}
                title={chosen ? `Change “${chosen.title}”` : 'Make a role'}
                onClose={close}
              >
                <RoleForm role={chosen} rights={rights} onSaved={saved} onCancel={close} />
              </Dialog>
            </div>
          )}
        </Load>
        <ConfirmDialog
          open={doing?.what === 'remove'}
          title={`Remove the role “${chosen?.title ?? ''}”?`}
          confirmLabel="Remove the role"
          danger
          onClose={close}
          onConfirm={async () => {
            if (!chosen) return;
            const params = { path: { role_id: chosen.id } };
            await unwrap(engine.DELETE('/api/v1/security/custom-roles/{role_id}', { params }));
            saved();
          }}
        >
          This works only when no group has the role. The app names the groups that still have it.
        </ConfirmDialog>
      </Card>
      {found.status === 'ready' && found.data.roles.length > 0 && <ProjectLabels />}
    </>
  );
}

function wordsOf(role: CustomRole, rights: RightWords[]): string {
  return rights
    .filter((one) => role.rights.includes(one.id))
    .map((one) => one.title)
    .join('. ');
}

function limitsOf(role: CustomRole): string {
  const parts = [
    role.business_units.length > 0 && `Business unit: ${role.business_units.join(' or ')}`,
    role.data_classes.length > 0 && `Class of data: ${role.data_classes.join(' or ')}`,
    role.regions.length > 0 && `Region: ${role.regions.join(' or ')}`,
  ];
  return parts.filter(Boolean).join('. ') || 'No limit';
}

function RoleForm(props: {
  role: CustomRole | null;
  rights: RightWords[];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { role, rights } = props;
  const form = useForm({
    initial: {
      title: role?.title ?? '',
      rights: role?.rights ?? (['look'] as Right[]),
      business_units: role?.business_units.join(', ') ?? '',
      data_classes: role?.data_classes.join(', ') ?? '',
      regions: role?.regions.join(', ') ?? '',
    },
    validate: ({ title }) => ({ title: title.trim() ? null : 'Enter a name.' }),
    onSubmit: async (values) => {
      const body = {
        title: values.title.trim(),
        rights: values.rights,
        business_units: listOf(values.business_units),
        data_classes: listOf(values.data_classes),
        regions: listOf(values.regions),
      };
      await unwrap(
        role
          ? engine.PUT('/api/v1/security/custom-roles/{role_id}', {
              params: { path: { role_id: role.id } },
              body,
            })
          : engine.POST('/api/v1/security/custom-roles', { body }),
      );
      props.onSaved();
    },
  });
  const chosen = form.values.rights;
  const several = 'Several with a comma between them. Leave it empty for no limit.';
  return (
    <Form
      form={form}
      submitLabel={role ? 'Save the role' : 'Make the role'}
      onCancel={props.onCancel}
    >
      <TextField label="Name" {...form.field('title')} />
      <fieldset className="nx-stack">
        <legend>What may people with this role do?</legend>
        <p>
          Every role sees dashboards, lists and logs. You can only give rights that you have
          yourself for all projects.
        </p>
        {rights
          .filter((one) => one.id !== 'look')
          .map((one) => (
            <CheckboxField
              key={one.id}
              label={one.title}
              checked={chosen.includes(one.id)}
              onChange={(on) =>
                form.set('rights', on ? [...chosen, one.id] : chosen.filter((it) => it !== one.id))
              }
            />
          ))}
      </fieldset>
      <TextField
        label="Only these business units"
        optional
        hint={several}
        {...form.field('business_units')}
      />
      <TextField
        label="Only these classes of data"
        optional
        hint={several}
        {...form.field('data_classes')}
      />
      <TextField label="Only these regions" optional hint={several} {...form.field('regions')} />
    </Form>
  );
}

// -- the labels of projects -------------------------------------------------------------------------- //

function ProjectLabels() {
  const labels = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/project-labels', { signal })),
    [],
  );
  const [chosen, setChosen] = useState<Labels | null>(null);
  return (
    <Card title="Data and region of each project">
      <div className="nx-stack">
        <p>
          Custom roles with a limit look at this. A project without a class of data or without a
          region fits no such limit, so these roles do not cover it.
        </p>
        <Load state={labels} loadingLabel="Loading the projects">
          {(rows) => (
            <DataTable
              label="Data and region of each project"
              layout="fit"
              rows={rows}
              rowId={(row) => row.project_id}
              columns={[
                { id: 'name', header: 'Project', cell: (row) => row.name, grow: 2 },
                { id: 'unit', header: 'Business unit', cell: (row) => row.business_unit },
                {
                  id: 'class',
                  header: 'Class of data',
                  cell: (row) => row.data_class ?? 'Not set',
                },
                { id: 'region', header: 'Region', cell: (row) => row.region ?? 'Not set' },
                {
                  id: 'change',
                  header: 'Change',
                  cell: (row) => (
                    <Button
                      size="small"
                      aria-label={`Change “${row.name}”`}
                      onClick={() => setChosen(row)}
                    >
                      Change
                    </Button>
                  ),
                },
              ]}
              whenEmpty={<EmptyState title="There is no project yet" />}
            />
          )}
        </Load>
      </div>
      <Dialog
        open={chosen !== null}
        title={`Data and region of “${chosen?.name ?? ''}”`}
        onClose={() => setChosen(null)}
      >
        {chosen && (
          <LabelsForm
            project={chosen}
            onCancel={() => setChosen(null)}
            onSaved={() => {
              setChosen(null);
              labels.reload();
            }}
          />
        )}
      </Dialog>
    </Card>
  );
}

function LabelsForm(props: { project: Labels; onSaved: () => void; onCancel: () => void }) {
  const { project } = props;
  const form = useForm({
    initial: { data_class: project.data_class ?? '', region: project.region ?? '' },
    onSubmit: async ({ data_class, region }) => {
      await unwrap(
        engine.PUT('/api/v1/security/project-labels/{project_id}', {
          params: { path: { project_id: project.project_id } },
          body: { data_class: data_class.trim() || null, region: region.trim() || null },
        }),
      );
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save" onCancel={props.onCancel}>
      <TextField
        label="Class of data"
        optional
        hint="In the words of your company, for example “internal”."
        {...form.field('data_class')}
      />
      <TextField
        label="Region"
        optional
        hint="In the words of your company, for example “EU”."
        {...form.field('region')}
      />
    </Form>
  );
}
