/** Decisions by ticket: which tool, whether it works, and who the people there are (INT-5). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  RadioField,
  SelectField,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { useRights } from '../../app/rights';
import { GATE_KINDS, type GateKind, gateKindWords } from './words';

type Tool = Schemas['TicketToolView'];
type Account = Schemas['TicketAccountView'];
type Person = Schemas['GatePersonView'];
type Kind = Tool['kind'];

export const TOOL_WORDS: Record<Kind, string> = { jira: 'Jira', servicenow: 'ServiceNow' };

export function TicketSettings({ projectId }: { projectId: string }) {
  const tickets = useRequest(
    async (signal) => {
      const params = { path: { project_id: projectId } };
      const [found, approvers] = await Promise.all([
        unwrap(
          engine.GET('/api/v1/registry/projects/{project_id}/ticket-tool', { params, signal }),
        ),
        unwrap(engine.GET('/api/v1/registry/projects/{project_id}/approvers', { params, signal })),
      ]);
      return { ...found, people: approvers.people };
    },
    [projectId],
  );
  return (
    <Load state={tickets} loadingLabel="Loading the settings for tickets">
      {(loaded) =>
        loaded.is_team ? (
          <Loaded projectId={projectId} first={loaded.tool} people={loaded.people} />
        ) : null
      }
    </Load>
  );
}

function Loaded(props: { projectId: string; first: Tool | null; people: readonly Person[] }) {
  const { projectId, first, people } = props;
  const [tool, setTool] = useState(first);
  const [editing, setEditing] = useState(false);
  const [ending, setEnding] = useState(false);
  const [account, setAccount] = useState<Account | null>(null);
  const mayManage = useRights()('manage', projectId);
  const name = tool ? TOOL_WORDS[tool.kind] : '';
  return (
    <Card
      title="Decisions by ticket"
      actions={
        mayManage && (
          <>
            {tool && <Button onClick={() => setEnding(true)}>End it</Button>}
            <Button onClick={() => setEditing(true)}>
              {tool ? 'Change' : 'Connect Jira or ServiceNow'}
            </Button>
          </>
        )
      }
    >
      {tool ? (
        <Connected tool={tool} mayManage={mayManage} onAccount={setAccount} />
      ) : (
        <EmptyState title="People decide only in the app">
          With Jira or ServiceNow connected, each open question also becomes a ticket there, and the
          answer comes back. Deciding in the app always works too.
        </EmptyState>
      )}
      {editing && (
        <ToolDialog
          projectId={projectId}
          tool={tool}
          onSaved={(next) => {
            setTool(next);
            setEditing(false);
          }}
          onClose={() => setEditing(false)}
        />
      )}
      {account && (
        <AccountDialog
          projectId={projectId}
          account={account}
          people={people}
          tool={name}
          onSaved={(next) => {
            setTool(next);
            setAccount(null);
          }}
          onClose={() => setAccount(null)}
        />
      )}
      <ConfirmDialog
        open={ending}
        title={`End the connection to ${name}?`}
        confirmLabel="End it"
        onConfirm={async () => {
          const next = await unwrap(
            engine.DELETE('/api/v1/registry/projects/{project_id}/ticket-tool', {
              params: { path: { project_id: projectId } },
            }),
          );
          setTool(next.tool);
          setEnding(false);
        }}
        onClose={() => setEnding(false)}
      >
        No new tickets are made, and an answer in an old one does not count any more. The tickets
        stay in {name}. Questions that are open wait in the app.
      </ConfirmDialog>
    </Card>
  );
}

function Connected(props: {
  tool: Tool;
  mayManage: boolean;
  onAccount: (account: Account) => void;
}) {
  const { tool, mayManage, onAccount } = props;
  const name = TOOL_WORDS[tool.kind];
  const columns: ReadonlyArray<Column<Account>> = [
    { id: 'account', header: `Account in ${name}`, cell: (row) => row.name, minWidth: 12 },
    {
      id: 'person',
      header: 'Person in the app',
      cell: (row) =>
        row.person_name ??
        (row.matched_by ? (
          'Nobody'
        ) : (
          <StatusLabel tone="warn">Not known, so it does not count</StatusLabel>
        )),
      minWidth: 14,
    },
    {
      id: 'how',
      header: 'How we know',
      cell: (row) => {
        if (row.matched_by) return `${row.matched_by} said so`;
        return row.person_name ? 'Both have the same email' : 'Nobody has said who it is';
      },
      minWidth: 12,
      grow: 2,
    },
    ...(mayManage
      ? [
          {
            id: 'change',
            header: 'Change',
            cell: (row: Account) => (
              <Button
                size="small"
                aria-label={`Say who it is: ${row.name}`}
                onClick={() => onAccount(row)}
              >
                Say who it is
              </Button>
            ),
            minWidth: 9,
          },
        ]
      : []),
  ];
  return (
    <>
      {tool.problem && (
        <Notice tone="bad" title={tool.problem}>
          {tool.next_step} It has not worked since{' '}
          {tool.failed_since ? formatDateTime(tool.failed_since) : 'the last look'}. Please decide
          in the app meanwhile. The tickets are brought up to date later.
        </Notice>
      )}
      <KeyValueList
        items={[
          {
            label: name,
            value: (
              <>
                {tool.url}, {tool.kind === 'jira' ? 'project' : 'table'} {tool.place}
              </>
            ),
          },
          {
            label: 'State',
            value: tool.problem ? (
              <StatusLabel tone="bad">Does not work</StatusLabel>
            ) : (
              <StatusLabel tone="good">
                {tool.worked_at ? `Works, last look ${formatDateTime(tool.worked_at)}` : 'Works'}
              </StatusLabel>
            ),
          },
          {
            label: 'Gets a ticket',
            value: new Intl.ListFormat('en').format(tool.gates.map((it) => gateKindWords(it))),
          },
          ...(tool.kind === 'jira'
            ? [
                {
                  label: 'The answer',
                  value: `“${tool.approved_status}” means approved, “${tool.refused_status}” means refused.`,
                },
              ]
            : []),
          {
            label: 'Set up',
            value: `${tool.changed_by}, ${formatDateTime(tool.changed_at)}`,
          },
        ]}
      />
      <DataTable
        label={`People who answered in ${name}`}
        layout="fit"
        columns={columns}
        rows={tool.accounts}
        rowId={(row) => row.id}
        whenEmpty={
          <EmptyState title="Nobody has answered a ticket yet">
            Whoever answers a ticket appears here.{' '}
            {tool.kind === 'jira' && !tool.account
              ? 'An admin then says once who each one is, because an email in Jira Data Center is no proof.'
              : 'The app finds the person by the email of the account.'}
          </EmptyState>
        }
      />
    </>
  );
}

const DEFAULT_GATES: ReadonlyArray<GateKind> = ['promotion', 'routing'];

function ToolDialog(props: {
  projectId: string;
  tool: Tool | null;
  onSaved: (tool: Tool | null) => void;
  onClose: () => void;
}) {
  const { projectId, tool, onSaved, onClose } = props;
  const form = useForm({
    initial: {
      kind: (tool?.kind ?? 'jira') as Kind,
      url: tool?.url ?? '',
      account: tool?.account ?? '',
      password: '',
      place: tool?.place ?? '',
      type: tool?.ticket_type ?? '',
      approved: tool?.approved_status ?? '',
      refused: tool?.refused_status ?? '',
      group: tool?.group ?? '',
      gates: (tool?.gates ?? DEFAULT_GATES) as readonly GateKind[],
      allow: tool !== null,
      inside: false,
    },
    validate: (values) => {
      const isJira = values.kind === 'jira';
      const need = (is: boolean, text: string, message: string) =>
        is && !text.trim() ? message : null;
      return {
        url: hostOf(values.url) ? null : 'Enter an address that starts with https://',
        account: need(!isJira, values.account, 'Enter the user name.'),
        password: need(!tool, values.password, 'Enter it.'),
        place: need(true, values.place, isJira ? 'Enter the key.' : 'Enter the table.'),
        type: need(isJira, values.type, 'Enter the issue type.'),
        approved: need(isJira, values.approved, 'Enter the status.'),
        refused: need(isJira, values.refused, 'Enter the status.'),
        gates: values.gates.length ? null : 'Choose at least one.',
        allow: values.allow ? null : 'Without this, the app cannot reach the tool.',
      };
    },
    onSubmit: async (values) => {
      const isJira = values.kind === 'jira';
      const saved = await unwrap(
        engine.PUT('/api/v1/registry/projects/{project_id}/ticket-tool', {
          params: { path: { project_id: projectId } },
          body: {
            kind: values.kind,
            url: values.url.trim(),
            account: values.account.trim(),
            ...(values.password ? { password: values.password } : {}),
            place: values.place.trim(),
            ticket_type: isJira ? values.type.trim() : '',
            approved_status: isJira ? values.approved.trim() : '',
            refused_status: isJira ? values.refused.trim() : '',
            group: isJira ? '' : values.group.trim(),
            gates: [...values.gates],
            allow_address: values.allow,
            is_internal: values.inside,
          },
        }),
      );
      onSaved(saved.tool);
    },
  });
  const { kind, gates, url } = form.values;
  const isJira = kind === 'jira';
  return (
    <Dialog open size="large" title="Decisions by ticket" onClose={onClose}>
      <Form form={form} submitLabel="Try it and save" onCancel={onClose}>
        <RadioField<Kind>
          label="Tool"
          inline
          options={[
            { value: 'jira', label: 'Jira' },
            { value: 'servicenow', label: 'ServiceNow' },
          ]}
          value={kind}
          onChange={(value) => {
            form.set('kind', value);
            form.set('place', value === 'servicenow' ? 'change_request' : '');
          }}
        />
        <TextField
          label="Address"
          hint={
            isJira
              ? 'For example https://bank.atlassian.net'
              : 'For example https://bank.service-now.com'
          }
          dir="ltr"
          spellCheck={false}
          {...form.field('url')}
        />
        <TextField
          label={isJira ? 'Email of the account' : 'User name'}
          hint={
            isJira
              ? 'For Jira Cloud. Leave it empty for Jira Data Center.'
              : 'An account that may write to the table and read approvals.'
          }
          optional={isJira}
          autoComplete="off"
          {...form.field('account')}
        />
        <TextField
          label={isJira ? 'API token or access token' : 'Password'}
          hint={
            tool
              ? 'Leave it empty to keep the one that is there.'
              : 'It is kept in the secret store of the server, and never shown again.'
          }
          type="password"
          autoComplete="off"
          optional={tool !== null}
          {...form.field('password')}
        />
        <TextField
          label={isJira ? 'Key of the project' : 'Table'}
          hint={isJira ? 'PAY, when the tickets are called PAY-12.' : 'Usually change_request.'}
          dir="ltr"
          spellCheck={false}
          {...form.field('place')}
        />
        {isJira ? (
          <>
            <TextField
              label="Issue type"
              hint="As Jira shows it, for example Task."
              {...form.field('type')}
            />
            <TextField
              label="Status that means approved"
              hint="Whoever moves the ticket there has approved it."
              {...form.field('approved')}
            />
            <TextField label="Status that means refused" {...form.field('refused')} />
          </>
        ) : (
          <TextField
            label="Assignment group"
            hint="Its name as ServiceNow shows it. The rules of ServiceNow say who has to approve."
            optional
            {...form.field('group')}
          />
        )}
        <fieldset className="registry-choices">
          <legend>Which questions get a ticket</legend>
          {GATE_KINDS.map((it) => (
            <CheckboxField
              key={it}
              label={gateKindWords(it)}
              checked={gates.includes(it)}
              onChange={(checked) =>
                form.set('gates', checked ? [...gates, it] : gates.filter((one) => one !== it))
              }
            />
          ))}
          {form.errors.gates && <p role="alert">{form.errors.gates}</p>}
        </fieldset>
        <CheckboxField
          label={`Let the app connect to ${hostOf(url) ?? 'this address'}`}
          hint="The ticket has the title, the results and the names on the page of the question. It has no text of documents."
          error={form.errors.allow}
          checked={form.values.allow}
          onChange={(value) => form.set('allow', value)}
        />
        <CheckboxField
          label="It is a computer inside our network"
          checked={form.values.inside}
          onChange={(value) => form.set('inside', value)}
        />
      </Form>
    </Dialog>
  );
}

function hostOf(url: string): string | null {
  try {
    const found = new URL(url.trim());
    return found.protocol === 'https:' || found.protocol === 'http:' ? found.host : null;
  } catch {
    return null;
  }
}

const NOBODY = 'nobody';

function AccountDialog(props: {
  projectId: string;
  account: Account;
  people: readonly Person[];
  tool: string;
  onSaved: (tool: Tool | null) => void;
  onClose: () => void;
}) {
  const { projectId, account, people, tool, onSaved, onClose } = props;
  const form = useForm({
    initial: { person: account.person_id ?? (account.matched_by ? NOBODY : '') },
    validate: ({ person }) => ({ person: person ? null : 'Choose who it is.' }),
    onSubmit: async ({ person }) => {
      const saved = await unwrap(
        engine.PUT('/api/v1/registry/projects/{project_id}/ticket-accounts', {
          params: { path: { project_id: projectId } },
          body: { account_id: account.id, person_id: person === NOBODY ? null : person },
        }),
      );
      onSaved(saved.tool);
    },
  });
  return (
    <Dialog open title={`Who is “${account.name}” in ${tool}?`} onClose={onClose}>
      <Form form={form} submitLabel="Save" onCancel={onClose}>
        <p>
          From now on, what this account answers counts as the answer of this person. Ask them when
          you are not sure. The activity log keeps who said so.
        </p>
        <SelectField
          label="Person in the app"
          placeholder="Choose somebody"
          options={[
            ...people.map((it) => ({ value: it.id, label: it.name })),
            { value: NOBODY, label: 'Nobody of this project' },
          ]}
          {...form.field('person')}
        />
      </Form>
    </Dialog>
  );
}
