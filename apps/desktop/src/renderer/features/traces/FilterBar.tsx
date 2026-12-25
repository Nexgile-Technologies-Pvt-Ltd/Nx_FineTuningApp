import { Button, SelectField, TextField, Toolbar } from '@nexgile/ui';
import { useState } from 'react';
import { dayOf, isEmpty, startOf } from './filter';
import { OPINIONS } from './opinionWords';
import type { Agent, Choices, Filter } from './requests';
import { ORIGINS, SIDES, STATES } from './words';

interface Props {
  filter: Filter;
  onChange: (filter: Filter) => void;
  agents: readonly Agent[];
  choices: Choices | null;
  /** Leaves out the state, the use and the rating of an answer. */
  short?: boolean;
}

type Listed = 'states' | 'origins' | 'sides' | 'opinions';

/** What to look for. The four that are used least often are behind "More filters". */
export function FilterBar({ filter, onChange, agents, choices, short = false }: Props) {
  const rare = filter.model || filter.version_id || filter.line_id || filter.task;
  const [more, setMore] = useState(Boolean(rare || filter.origins?.length));
  const change = (part: Partial<Filter>) => onChange({ ...filter, ...part });

  function list(name: Listed, label: string, words: Record<string, string>) {
    const chosen: readonly string[] = filter[name] ?? [];
    return (
      <SelectField
        label={label}
        value={chosen.length > 1 ? 'several' : (chosen[0] ?? '')}
        onChange={(value) => value !== 'several' && change({ [name]: value ? [value] : [] })}
        options={[
          { value: '', label: 'All' },
          ...(chosen.length > 1
            ? [{ value: 'several', label: chosen.map((it) => words[it]).join(' or ') }]
            : []),
          ...Object.entries(words).map(([value, text]) => ({ value, label: text })),
        ]}
      />
    );
  }

  function one(
    name: 'agent_id' | 'model' | 'version_id' | 'line_id' | 'task',
    label: string,
    options: readonly { value: string; label: string }[],
  ) {
    const value = filter[name] ?? '';
    if (options.length === 0 && !value) return null;
    const known = !value || options.some((it) => it.value === value);
    return (
      <SelectField
        label={label}
        value={value}
        onChange={(next) => change({ [name]: next || null })}
        options={[
          { value: '', label: 'All' },
          ...options,
          ...(known ? [] : [{ value, label: value }]),
        ]}
      />
    );
  }

  const plain = (values: readonly string[] | undefined) =>
    (values ?? []).map((value) => ({ value, label: value }));
  const named = (values: readonly { id: string; name: string }[] | undefined) =>
    (values ?? []).map(({ id, name }) => ({ value: id, label: name }));

  return (
    <Toolbar label="Filters">
      {one(
        'agent_id',
        'Agent',
        agents.map((it) => ({ value: it.agent_id, label: it.agent_name })),
      )}
      {!short && (
        <>
          {list('states', 'State', STATES)}
          {list('sides', 'Use', SIDES)}
          {list('opinions', 'Rating', OPINIONS)}
        </>
      )}
      <TextField
        label="First day"
        type="date"
        value={dayOf(filter.since)}
        onChange={(day) => change({ since: startOf(day) })}
      />
      <TextField
        label="Last day"
        type="date"
        value={dayOf(filter.until, 1)}
        onChange={(day) => change({ until: startOf(day, 1) })}
      />
      {more && (
        <>
          {!short && list('origins', 'From', ORIGINS)}
          {one('model', 'Model', plain(choices?.models))}
          {one('version_id', 'Version', named(choices?.versions))}
          {one('line_id', 'Model line', named(choices?.lines))}
          {one('task', 'Task', plain(choices?.tasks))}
        </>
      )}
      {!more && (
        <Button variant="quiet" onClick={() => setMore(true)}>
          More filters
        </Button>
      )}
      {!isEmpty(filter) && (
        <Button variant="quiet" onClick={() => onChange({})}>
          Clear the filters
        </Button>
      )}
    </Toolbar>
  );
}
