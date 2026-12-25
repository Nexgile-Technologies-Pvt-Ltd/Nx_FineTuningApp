/**
 * Tool-using agents (TRN-14). An agent calls tools over several turns, and trains against
 * simulated tools, never against real systems. Here: the simulated tools, the choice of them at
 * the launch, how the agent uses them in a run, and its conversations with each tool call.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  Form,
  type FormState,
  formatDateTime,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  PageHeader,
  plural,
  RadioField,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type ChartSource, defineChart } from '@nexgile/ui/charts';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import type { StageOfRun } from './charts';
import { type LaunchValues, MOST_TURNS } from './choices';
import { placeOf, type RewardEvent, type RewardSample, type StageValues } from './data';
import { WithLine } from './WithLine';
import './training.css';

export type ToolSet = Schemas['ToolSetView'];
type Tool = ToolSet['tools'][number];
type Message = RewardSample['conversation'][number];
type AnswerKind = NonNullable<Message['simulated']>;

/** More than this share of conversations or calls that went wrong needs a look (proposed). */
const MANY = 0.2;

/** The same sentence wherever the tools of a run appear: the simulator was never compared. */
export function SimulatedNotice() {
  return (
    <Notice tone="warn" title="The tools were simulated">
      Each tool answers from a table of recorded or made-up answers. The answers were not compared
      with the real tools, so a model trained against them can act differently with those. Try the
      model with the real tools before you use it.
    </Notice>
  );
}

export function ToolsScreen(props: ScreenProps) {
  return (
    <WithLine path="/training/tools" screen={props}>
      {(projectId, lineId) => <Tools projectId={projectId} lineId={lineId} />}
    </WithLine>
  );
}

function Tools({ projectId, lineId }: { projectId: string; lineId: string }) {
  const [shown, setShown] = useState<ToolSet | null>(null);
  const sets = useToolSets(lineId);
  return (
    <div className="nx-stack">
      <PageHeader
        title="Simulated tools"
        trail={<Link to={`/training?${placeOf(projectId, lineId)}`}>Training</Link>}
      >
        An agent answers over several turns and calls tools on the way. It trains against simulated
        tools, never against real systems: each tool answers from a table, and a run cannot reach
        any address. The table comes from the tool calls recorded in a dataset, from a file that you
        write, or from both. Calls recorded in the validation part are answered only in the test, so
        the test shows whether the model can use answers that it has not seen.
      </PageHeader>
      <NewToolSet
        projectId={projectId}
        lineId={lineId}
        onDone={(made) => {
          setShown(made);
          sets.reload();
        }}
      />
      {shown && <ToolSetResult tools={shown} />}
      <Load state={sets} loadingLabel="Loading the simulated tools">
        {({ items }) => <EarlierToolSets sets={items} onOpen={setShown} />}
      </Load>
    </div>
  );
}

function useToolSets(lineId: string) {
  return useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/tool-sets', {
          params: { query: { line_id: lineId } },
          signal,
        }),
      ),
    [lineId],
  );
}

interface ToolSetValues {
  name: string;
  dataset: string;
  file: string;
}

/** A made-up example of the format, shown as the hint of the file. */
const EXAMPLE = `{"schema": "nx.tools/v1", "tools": [{"name": "find_policy", "description": "Finds a policy.", "parameters": {"type": "object", "properties": {"policy_id": {"type": "string"}}, "required": ["policy_id"]}, "answers": [{"when": {"policy_id": "P-1"}, "result": {"holder": "Ana"}}], "otherwise": {"error": "There is no such policy."}}]}`;

function NewToolSet(props: { projectId: string; lineId: string; onDone: (made: ToolSet) => void }) {
  const { projectId, lineId } = props;
  const options = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/options', {
          params: { query: { project_id: projectId, line_id: lineId } },
          signal,
        }),
      ),
    [projectId, lineId],
  );
  return (
    <Card title="New simulated tools">
      <Load state={options} loadingLabel="Loading the datasets">
        {({ datasets }) => (
          <ToolSetForm {...props} datasets={datasets.filter((it) => it.kinds.includes('chat'))} />
        )}
      </Load>
    </Card>
  );
}

function ToolSetForm(props: {
  projectId: string;
  lineId: string;
  datasets: readonly Schemas['DatasetOption'][];
  onDone: (made: ToolSet) => void;
}) {
  const form = useForm<ToolSetValues>({
    initial: { name: '', dataset: props.datasets[0]?.version_id ?? '', file: '' },
    validate: (values) => ({
      name: values.name.trim() ? null : 'Enter a name.',
      dataset:
        values.dataset || values.file.trim()
          ? null
          : 'Choose a dataset version with recorded tool calls, or write a file below.',
    }),
    onSubmit: async (values) => {
      const made = await unwrap(
        engine.POST('/api/v1/training/tool-sets', {
          body: {
            project_id: props.projectId,
            line_id: props.lineId,
            name: values.name.trim(),
            ...(values.dataset && { dataset_version_id: values.dataset }),
            ...(values.file.trim() && { file: values.file }),
          },
        }),
      );
      form.set('file', '');
      props.onDone(made);
    },
  });
  return (
    <Form form={form} submitLabel="Make the simulated tools">
      <TextField label="Name" {...form.field('name')} />
      <SelectField
        label="Dataset version with recorded tool calls"
        optional
        hint="Its conversations give the tools that they call, their descriptions, and the answers that they got. Keys and passwords in them are replaced."
        options={[
          { value: '', label: 'None, only the file below' },
          ...props.datasets.map((it) => ({ value: it.version_id, label: it.name })),
        ]}
        {...form.field('dataset')}
      />
      <TextAreaField
        label="Your own tools, as an nx.tools/v1 file"
        optional
        hint={
          <>
            Your descriptions win over the recorded ones, and your answers come first. Add made-up
            answers where nothing was recorded, and mark an answer with{' '}
            <code>"test_only": true</code> to give it only in the test. For example:{' '}
            <code>{EXAMPLE}</code>
          </>
        }
        {...form.field('file')}
      />
    </Form>
  );
}

const toolColumns: ReadonlyArray<Column<Tool>> = [
  { id: 'name', header: 'Tool', cell: (it) => <code>{it.name}</code>, minWidth: 8 },
  { id: 'description', header: 'What it does', cell: (it) => it.description, grow: 3 },
  {
    id: 'values',
    header: 'Values',
    cell: (it) =>
      it.parameters.length === 0
        ? 'none'
        : it.parameters
            .map((name) => (it.required.includes(name) ? `${name} (needed)` : name))
            .join(', '),
    grow: 2,
  },
  { id: 'answers', header: 'Answers', cell: (it) => formatNumber(it.answers), align: 'end' },
  {
    id: 'recorded',
    header: 'Recorded',
    cell: (it) => formatNumber(it.answers - it.made_up),
    align: 'end',
  },
  {
    id: 'test',
    header: 'Only in the test',
    cell: (it) => formatNumber(it.test_only),
    align: 'end',
  },
  {
    id: 'otherwise',
    header: 'Values without an answer get',
    cell: (it) => (it.otherwise ? 'Your made-up answer' : 'An error'),
    minWidth: 10,
  },
];

export function ToolSetResult({ tools }: { tools: ToolSet }) {
  const [file, setFile] = useState(false);
  return (
    <Card title={`“${tools.name}”, made ${formatDateTime(tools.made_at)}`}>
      <SimulatedNotice />
      {tools.test_only === 0 && (
        <Notice tone="warn" title="No answer is kept for the test">
          The test can then only ask what training asked. Record calls in the validation part of the
          dataset, or mark answers with <code>"test_only": true</code>.
        </Notice>
      )}
      {tools.notes.length > 0 && (
        <ul className="tr-limits" aria-label="Notes">
          {tools.notes.map((it) => (
            <li key={it}>{it}</li>
          ))}
        </ul>
      )}
      <KeyValueList
        items={[
          { label: 'Tools', value: formatNumber(tools.tools.length) },
          { label: 'Answers', value: formatNumber(tools.answers) },
          { label: 'Recorded', value: formatNumber(tools.answers - tools.made_up) },
          { label: 'Made up', value: formatNumber(tools.made_up) },
          { label: 'Given only in the test', value: formatNumber(tools.test_only) },
          { label: 'Keys and passwords replaced', value: formatNumber(tools.hidden_secrets) },
          { label: 'Made by', value: tools.made_by },
        ]}
      />
      <DataTable
        label={`Tools of “${tools.name}”`}
        columns={toolColumns}
        rows={tools.tools}
        rowId={(it) => it.name}
        layout="fit"
      />
      <div>
        <Button variant="quiet" onClick={() => setFile(!file)} aria-expanded={file}>
          {file ? 'Hide the file' : 'Show the file with every answer'}
        </Button>
      </div>
      {file && <ToolSetFile id={tools.id} />}
    </Card>
  );
}

function ToolSetFile({ id }: { id: string }) {
  const file = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/tool-sets/{tool_set_id}/file', {
          params: { path: { tool_set_id: id } },
          signal,
        }),
      ),
    [id],
  );
  return (
    <Load state={file} loadingLabel="Loading the file">
      {({ text }) => (
        <CodeView label="nx.tools/v1" text={JSON.stringify(JSON.parse(text), null, 2)} />
      )}
    </Load>
  );
}

function EarlierToolSets(props: { sets: readonly ToolSet[]; onOpen: (tools: ToolSet) => void }) {
  if (props.sets.length === 0)
    return (
      <EmptyState title="This model line has no simulated tools yet">
        Make them above. A reinforcement tuning run can then use them.
      </EmptyState>
    );
  const columns: ReadonlyArray<Column<ToolSet>> = [
    { id: 'when', header: 'Made', cell: (it) => formatDateTime(it.made_at), minWidth: 10 },
    { id: 'name', header: 'Name', cell: (it) => it.name, grow: 2 },
    {
      id: 'tools',
      header: 'Tools',
      cell: (it) => it.tools.map((tool) => tool.name).join(', '),
      grow: 2,
    },
    { id: 'answers', header: 'Answers', cell: (it) => formatNumber(it.answers), align: 'end' },
    {
      id: 'test',
      header: 'Only in the test',
      cell: (it) => formatNumber(it.test_only),
      align: 'end',
    },
    {
      id: 'open',
      header: 'Details',
      cell: (it) => (
        <Button variant="quiet" onClick={() => props.onOpen(it)}>
          Show the tools
        </Button>
      ),
    },
  ];
  return (
    <Card title="Earlier simulated tools">
      <DataTable
        label="Earlier simulated tools of this model line"
        columns={columns}
        rows={props.sets}
        rowId={(it) => it.id}
      />
    </Card>
  );
}

/** The value of the launch form: the part `stages[].tools` of the run file without its turns. */
export const toolsValue = (tools: ToolSet): string =>
  JSON.stringify({ tool_set_id: tools.id, digest: tools.digest });

/** Tools for the launch: none, or simulated tools of this model line with a limit of turns. */
export function ToolsChoice(props: {
  projectId: string;
  lineId: string;
  form: FormState<LaunchValues>;
}) {
  const { form } = props;
  const sets = useToolSets(props.lineId);
  const making = `/training/tools?${placeOf(props.projectId, props.lineId)}`;
  if (sets.status === 'error') return <ErrorState problem={sets.problem} compact />;
  return (
    <Load state={sets} loadingLabel="Loading the simulated tools">
      {({ items }) => (
        <>
          <RadioField<string>
            label="Tools the model may call"
            hint={
              <>
                An agent trains against simulated tools, never against real systems.{' '}
                <Link to={making}>Make simulated tools</Link> from recorded calls or a file.
              </>
            }
            options={[
              { value: '', label: 'No tools', hint: 'The model answers in one turn.' },
              ...items.map((it) => ({
                value: toolsValue(it),
                label: it.name,
                hint: `${it.tools.map((tool) => tool.name).join(', ')}. ${plural(it.answers, 'answer', 'answers')}, ${formatNumber(it.test_only)} of them only in the test. Made ${formatDateTime(it.made_at)}.`,
              })),
            ]}
            {...form.field('tools')}
          />
          {form.values.tools && (
            <NumberField
              label="Most tool turns in one conversation"
              hint={`From 1 to ${MOST_TURNS}. A conversation that still calls a tool after the last turn gets no reward.`}
              {...form.field('max_turns')}
            />
          )}
        </>
      )}
    </Load>
  );
}

// The run screen

const share = (value: number | null | undefined) =>
  value == null ? 'no data' : formatShare(value);
const calls = (value: number | null | undefined) =>
  value == null ? 'no data' : formatNumber(value, { maximumFractionDigits: 1 });

/** Whether this part of the run trained an agent. */
export const hasTools = (values: StageValues) => values.rewards.some((it) => it.tool_calls != null);

function source({ run, datasetVersion, values }: StageOfRun): ChartSource {
  const rewards = values.rewards.filter((it) => it.tool_calls != null);
  const [first] = rewards;
  const last = rewards.at(-1);
  return {
    name: `Tool calls of ${run.model_name} against simulated tools, written by the worker`,
    datasetVersion,
    timeRange: first && last ? { from: first.at, to: last.at } : null,
    sampleSize: rewards.length,
    unit: ['step', 'steps'],
    madeUp: run.sample,
  };
}

export const toolChart = defineChart<StageOfRun>({
  id: 'agent-tools',
  question: 'Does the model call the tools right, and do its conversations end?',
  headline: ({ values }) => {
    const last = values.rewards.filter((it) => it.tool_calls != null).at(-1);
    const check = values.graderChecks.at(-1);
    if (!last)
      return { finding: 'No conversation has been graded yet', action: null, tone: 'info' };
    const step = formatNumber(last.step);
    if ((last.unfinished ?? 0) > MANY)
      return {
        finding: `${share(last.unfinished)} of the conversations of step ${step} still called a tool after the last turn. They get no reward`,
        action: 'Allow more turns, or check that the tools answer what the questions need.',
        tone: 'warn',
      };
    if ((last.tool_errors ?? 0) > MANY)
      return {
        finding: `${share(last.tool_errors)} of the tool calls of step ${step} got an error from the simulator`,
        action:
          'Look at the conversations below: the model calls a tool that does not exist, or with wrong values.',
        tone: 'warn',
      };
    if (last.tool_calls === 0)
      return {
        finding: `The model called no tool in step ${step}`,
        action: 'Train it on conversations with tool calls first, or check its chat template.',
        tone: 'warn',
      };
    if (check && check.unseen_tool_answers === 0)
      return {
        finding: `The check of step ${formatNumber(check.step)} gave no tool answer that training had not given`,
        action:
          'Record calls in the validation part of the dataset, or mark answers as given only in the test.',
        tone: 'warn',
      };
    return {
      finding: `The model made ${calls(last.tool_calls)} tool calls in a conversation in step ${step}, and ${share(last.tool_errors)} of them got an error${
        check?.unseen_tool_answers
          ? `. The check of step ${formatNumber(check.step)} gave ${plural(check.unseen_tool_answers, 'answer', 'answers')} that training never gave`
          : ''
      }`,
      action: null,
      tone: 'good',
    };
  },
  source,
  plot: ({ values }) => {
    const rewards = values.rewards.filter((it) => it.tool_calls != null);
    return {
      kind: 'line',
      x: { label: 'Step', kind: 'number' },
      y: { label: 'Share', kind: 'number', format: formatShare },
      series: [
        {
          id: 'errors',
          name: 'Tool calls that got an error',
          marks: rewards.map((it) => ({
            x: it.step,
            y: it.tool_errors ?? null,
            ...((it.tool_errors ?? 0) > MANY ? { tone: 'warn' as const, note: 'many errors' } : {}),
          })),
        },
        {
          id: 'unfinished',
          name: 'Conversations that did not end',
          muted: true,
          marks: rewards.map((it) => ({
            x: it.step,
            y: it.unfinished ?? null,
            ...((it.unfinished ?? 0) > MANY
              ? { tone: 'warn' as const, note: 'many did not end' }
              : {}),
          })),
        },
      ],
      references: [],
    };
  },
  behind: ({ mark }, { values }) => <ToolRows values={values} step={Number(mark.x)} />,
});

const AROUND = 10;

const toolRowColumns: ReadonlyArray<Column<RewardEvent>> = [
  { id: 'step', header: 'Step', cell: (it) => formatNumber(it.step), align: 'end', minWidth: 4 },
  {
    id: 'calls',
    header: 'Calls in a conversation',
    cell: (it) => calls(it.tool_calls),
    align: 'end',
  },
  {
    id: 'errors',
    header: 'Calls with an error',
    cell: (it) => share(it.tool_errors),
    align: 'end',
  },
  { id: 'unfinished', header: 'Did not end', cell: (it) => share(it.unfinished), align: 'end' },
];

function ToolRows({ values, step }: { values: StageValues; step: number }) {
  return (
    <DataTable
      label={`Tool calls of the steps around ${step}`}
      columns={toolRowColumns}
      rows={values.rewards.filter(
        (it) => it.tool_calls != null && Math.abs(it.step - step) <= AROUND,
      )}
      rowId={(it) => String(it.step)}
      layout="fit"
    />
  );
}

const KIND_WORDS: Record<AnswerKind, string> = {
  recorded: 'recorded answer',
  made_up: 'made-up answer',
  test_only: 'answer given only in the test',
  error: 'error of the simulator',
};

const ROLE_WORDS: Record<string, string> = {
  system: 'Instructions',
  user: 'Question',
  assistant: 'Model',
};

function Said({ message }: { message: Message }) {
  if (message.role === 'tool')
    return (
      <>
        <strong>
          Tool {message.name ?? ''}, {message.simulated ? KIND_WORDS[message.simulated] : 'answer'}:
        </strong>{' '}
        <code dir="auto">{message.content}</code>
      </>
    );
  return (
    <>
      <strong>{ROLE_WORDS[message.role] ?? message.role}:</strong>{' '}
      {message.content && <span dir="auto">{message.content}</span>}
      {message.tool_calls.length > 0 && (
        <ul className="tr-calls">
          {message.tool_calls.map((call, at) => (
            // A model may call the same tool with the same values twice, so the place names it.
            <li key={at}>
              Calls <code>{call.name}</code> with <code dir="auto">{call.arguments}</code>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** A whole conversation of the model, with each tool call and where its answer came from. */
export function Conversation(props: { sample: RewardSample; verdict: string }) {
  const { sample } = props;
  const label = `Step ${formatNumber(sample.step)}, ${
    sample.purpose === 'check' ? 'a validation question' : 'a training question'
  }`;
  return (
    <article className="tr-talk" aria-label={label}>
      <h3>
        {label}: {props.verdict}
      </h3>
      <ol>
        {sample.conversation.map((message, at) => (
          // The conversation never changes, so its place is its name.
          <li key={at} className={`tr-talk-${message.role}`}>
            <Said message={message} />
          </li>
        ))}
      </ol>
      <p className="nx-hint">
        Answer of the row: <span dir="auto">{sample.reference}</span>.{' '}
        {sample.reason || 'The graders gave no reason.'}
      </p>
    </article>
  );
}
