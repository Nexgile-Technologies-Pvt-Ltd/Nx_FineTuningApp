/** A policy in the order in which it decides, in the engine's own sentences. */
import { Button, Card, KeyValueList } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { type Policy, moved, type Words } from './policy';
import { type Editing, MoveButtons } from './PolicyForms';

export interface EditParts {
  open: (editing: Editing) => void;
  change: (policy: Policy) => void;
}

export function PolicyParts(props: { policy: Policy; words: Words; edit?: EditParts }) {
  const { policy, words, edit } = props;
  const add = (label: string, editing: Editing) =>
    edit && (
      <Button size="small" icon="add" onClick={() => edit.open(editing)}>
        {label}
      </Button>
    );
  const tools = (name: string, editing: Editing, without: () => Policy) =>
    edit && (
      <>
        <Button size="small" aria-label={`Change “${name}”`} onClick={() => edit.open(editing)}>
          Change
        </Button>{' '}
        <Button size="small" aria-label={`Remove “${name}”`} onClick={() => edit.change(without())}>
          Remove
        </Button>
      </>
    );
  const values = [
    { label: 'Data classes', value: policy.data_classes.join(', ') || 'None' },
    { label: 'Regions', value: policy.regions.join(', ') || 'None' },
    { label: 'User groups', value: policy.user_groups.join(', ') || 'None' },
  ];
  return (
    <>
      <Card
        title="1. Hard limits come first"
        actions={add('Add a hard limit', { part: 'limit', old: null })}
      >
        <Parts nothing="No hard limit. Every model may answer every request.">
          {policy.limits.map((limit) => (
            <li key={limit.id}>
              <strong>{limit.name}.</strong> {words.limits[limit.id]}{' '}
              {tools(limit.name, { part: 'limit', old: limit }, () => ({
                ...policy,
                limits: policy.limits.filter((one) => one.id !== limit.id),
              }))}
            </li>
          ))}
        </Parts>
      </Card>
      <Card
        title="2. Then the passed tests of the task"
        actions={
          <>
            {add('Add a task', { part: 'task', old: null })}
            {add('Add a sign', { part: 'sign', old: null })}
          </>
        }
      >
        <Parts nothing="No task yet. Each request stays with the usual model of its agent.">
          {policy.tasks.map((task) => (
            <li key={task.name}>
              <strong>{task.name}</strong>, {words.tasks[task.name]}{' '}
              {tools(task.name, { part: 'task', old: task }, () => ({
                ...policy,
                tasks: policy.tasks.filter((one) => one.name !== task.name),
              }))}
            </li>
          ))}
          {policy.task_rules.map((sign) => (
            <li key={sign.id}>
              {words.task_rules[sign.id]}{' '}
              {tools(`Sign for ${sign.task}`, { part: 'sign', old: sign }, () => ({
                ...policy,
                task_rules: policy.task_rules.filter((one) => one.id !== sign.id),
              }))}
            </li>
          ))}
        </Parts>
      </Card>
      <Card
        title="3. Then the first rule that fits"
        actions={add('Add a rule', { part: 'rule', old: null })}
      >
        <Parts ordered nothing="No rule yet. Each request stays with the usual model of its agent.">
          {policy.rules.map((rule, index) => (
            <li key={rule.id}>
              <strong>{rule.name}.</strong> {words.rules[rule.id]}{' '}
              {tools(rule.name, { part: 'rule', old: rule }, () => ({
                ...policy,
                rules: policy.rules.filter((one) => one.id !== rule.id),
              }))}
              {edit && (
                <MoveButtons
                  name={rule.name}
                  index={index}
                  count={policy.rules.length}
                  onMove={(by) => edit.change({ ...policy, rules: moved(policy.rules, index, by) })}
                />
              )}
            </li>
          ))}
        </Parts>
        <p className="nx-hint">
          When no rule fits, or no model of the rule may answer, the usual model of the agent
          answers. The hard limits count for it too.
        </p>
      </Card>
      <Card
        title="4. When a model fails"
        actions={
          edit && (
            <Button size="small" onClick={() => edit.open({ part: 'fallback' })}>
              Change what happens
            </Button>
          )
        }
      >
        <p>{words.fallback}</p>
        <p className="nx-hint">
          The next model is the next one of the same rule, and then the usual model of the agent. A
          model that fails several times in a row is paused, and tried again by itself.
        </p>
      </Card>
      <Card
        title="5. Conversations and hard cases"
        actions={
          <>
            {edit && (
              <Button size="small" onClick={() => edit.open({ part: 'conversation' })}>
                Change the time
              </Button>
            )}
            {add('Add a rule for hard cases', { part: 'hard_case', old: null })}
          </>
        }
      >
        <p>{words.conversation}</p>
        <Parts
          ordered
          nothing="No rule for hard cases. Each answer counts, however unsure its model is."
        >
          {policy.hard_cases.map((hard, index) => (
            <li key={hard.id}>
              <strong>{hard.name}.</strong> {words.hard_cases[hard.id]}{' '}
              {tools(hard.name, { part: 'hard_case', old: hard }, () => ({
                ...policy,
                hard_cases: policy.hard_cases.filter((one) => one.id !== hard.id),
              }))}
              {edit && (
                <MoveButtons
                  name={hard.name}
                  index={index}
                  count={policy.hard_cases.length}
                  onMove={(by) =>
                    edit.change({ ...policy, hard_cases: moved(policy.hard_cases, index, by) })
                  }
                />
              )}
            </li>
          ))}
        </Parts>
        {policy.hard_cases.length > 0 && (
          <p className="nx-hint">
            The first rule for a task decides. A hard case costs both answers. When the stronger
            model may not answer, or fails, the agent gets the first answer with a mark in the
            header x-nx-not-passed-up.
          </p>
        )}
      </Card>
      <Card
        title="Values that a request can have"
        actions={
          edit && (
            <Button size="small" onClick={() => edit.open({ part: 'values' })}>
              Change the values
            </Button>
          )
        }
      >
        <KeyValueList items={values} />
      </Card>
    </>
  );
}

function Parts(props: { ordered?: boolean; nothing: string; children: ReactNode[] }) {
  const parts = props.children.flat();
  if (parts.length === 0) return <p>{props.nothing}</p>;
  return props.ordered ? <ol>{parts}</ol> : <ul>{parts}</ul>;
}
