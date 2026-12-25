/** One change: before and after, what it is about, and the decision for each of them. */
import {
  Button,
  Card,
  DataTable,
  formatDateTime,
  KeyValueList,
  Notice,
  StatusLabel,
  type Tone,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { Link } from 'react-router';
import { DecideDialog } from './DecideDialog';
import {
  type ChangeItem,
  formatDay,
  type LicenceClass,
  LicenceLabel,
  type ModelChange,
  PURPOSES,
  Source,
} from './words';

const DIRECTIONS: Record<ModelChange['direction'], string> = {
  stricter: 'stricter than before',
  more_open: 'more open than before',
  other: 'a new version',
};

const STATES: Record<ChangeItem['state'], { tone: Tone; words: string }> = {
  noted: { tone: 'quiet', words: 'Nothing to do' },
  open: { tone: 'warn', words: 'Waits for a decision' },
  checked: { tone: 'good', words: 'Checked again, allowed' },
  replace: { tone: 'info', words: 'Another model takes over' },
  accepted: { tone: 'good', words: 'Accepted' },
  taken_back: { tone: 'quiet', words: 'The change was taken back' },
  newer_change: { tone: 'quiet', words: 'Changed once more, decide there' },
};
const CLOSED = new Set<ChangeItem['state']>(['noted', 'taken_back', 'newer_change']);

const PLACES: Record<ChangeItem['kind'], { words: string; to: (item: ChangeItem) => string }> = {
  line: { words: 'Model line', to: (item) => `/projects/lines/${item.subject_id}` },
  dataset: { words: 'Dataset version', to: (item) => `/datasets/versions/${item.subject_id}` },
  route: { words: 'Router', to: () => '/router/models' },
};

export function ChangeCard(props: {
  change: ModelChange;
  /** The older change that this one takes back, and the newer one that takes this one back. */
  takenBack: ModelChange | undefined;
  takenBackBy: ModelChange | undefined;
  onDecided: () => void;
}) {
  const { change, takenBack, takenBackBy, onDecided } = props;
  const [deciding, setDeciding] = useState<ChangeItem | null>(null);
  const names = change.model_names.join(', ');
  const isDate = change.kind === 'retirement';
  const isClosed = (item: ChangeItem) => takenBackBy !== undefined || CLOSED.has(item.state);
  const canDecide = !change.items.every(isClosed);
  return (
    <Card title={isDate ? `${names}: day of retirement` : `${names}: licence and terms`}>
      <div className="nx-row">
        <StatusLabel tone={change.is_warning ? 'warn' : 'info'}>
          {change.is_warning ? 'Warning' : 'Note'}
          {isDate ? '' : `, ${DIRECTIONS[change.direction]}`}
        </StatusLabel>
        <span className="nx-hint">Found on {formatDateTime(change.found_at)}</span>
      </div>
      {takenBack && (
        <Notice
          tone="info"
          title={`This takes back the change of ${formatDateTime(takenBack.found_at)}.`}
        />
      )}
      {takenBackBy && (
        <Notice
          tone="info"
          title={`This change was taken back on ${formatDateTime(takenBackBy.found_at)}.`}
        />
      )}
      <KeyValueList
        items={[
          { label: 'Before', value: <Side change={change} side={change.before} /> },
          { label: 'Now', value: <Side change={change} side={change.after} /> },
        ]}
      />
      {change.items.length === 0 ? (
        <p>No model line, dataset or route of yours uses it.</p>
      ) : (
        <DataTable
          label={`What the change of ${names} is about`}
          layout="fit"
          rows={change.items}
          rowId={(item) => item.id}
          columns={[
            {
              id: 'subject',
              header: 'What uses it',
              grow: 2,
              minWidth: 12,
              cell: (item) => (
                <div>
                  <Link to={PLACES[item.kind].to(item)}>{item.subject_name}</Link>
                  <div className="nx-hint">
                    {PLACES[item.kind].words}
                    {change.model_names.length > 1 && `, ${item.model_name}`}
                  </div>
                </div>
              ),
            },
            {
              id: 'use',
              header: 'Used as',
              grow: 2,
              minWidth: 12,
              cell: (item) => (
                <div>
                  {PURPOSES[item.purpose].title}
                  <UseNote item={item} isDate={isDate} />
                </div>
              ),
            },
            {
              id: 'state',
              header: 'Decision',
              grow: 2,
              minWidth: 12,
              cell: (item) => <State item={item} />,
            },
            ...(canDecide
              ? [
                  {
                    id: 'decide',
                    header: 'Action',
                    minWidth: 9,
                    cell: (item: ChangeItem) =>
                      isClosed(item) ? null : (
                        <Button
                          size="small"
                          aria-label={`${item.state === 'open' ? 'Decide about' : 'Change the decision about'} “${item.subject_name}”`}
                          onClick={() => setDeciding(item)}
                        >
                          {item.state === 'open' ? 'Decide' : 'Change'}
                        </Button>
                      ),
                  },
                ]
              : []),
          ]}
        />
      )}
      {deciding && (
        <DecideDialog
          item={deciding}
          isDate={isDate}
          onClose={() => setDeciding(null)}
          onDecided={() => {
            setDeciding(null);
            onDecided();
          }}
        />
      )}
    </Card>
  );
}

function Side(props: { change: ModelChange; side: ModelChange['before'] }): ReactNode {
  const { change, side } = props;
  if (change.kind === 'retirement') {
    if (!side.retires_on) return 'No day is known';
    const day = `Switched off on ${formatDay(side.retires_on)}`;
    return side.source_url ? <Source url={side.source_url}>{day}</Source> : day;
  }
  if (side.licences.length === 0) return <LicenceLabel name={null} kind="unknown" />;
  return (
    <div className="nx-stack">
      {side.licences.map((terms) => (
        <div key={`${terms.name} ${terms.version}`}>
          <LicenceLabel name={terms.name} kind={terms.licence_class as LicenceClass} />
          <p>{terms.summary}</p>
          <p className="nx-hint">
            <Source url={terms.url}>Read the terms</Source> of version {terms.version}, as we read
            them on {formatDay(terms.read_on)}
          </p>
        </div>
      ))}
    </div>
  );
}

/** What the gate says about a new use, and that the use of today goes on. */
function UseNote({ item, isDate }: { item: ChangeItem; isDate: boolean }) {
  const notes = [];
  if (!isDate && item.after && item.after !== 'allowed') {
    notes.push('A new use is refused. What is there goes on.');
  }
  if (item.kind === 'dataset') {
    notes.push(
      item.terms_version
        ? `Its rows keep the terms of version ${item.terms_version}.`
        : 'It does not say which version of the terms its rows came with.',
    );
  }
  if (item.last_used_at) notes.push(`Last used on ${formatDateTime(item.last_used_at)}.`);
  return notes.length > 0 ? <div className="nx-hint">{notes.join(' ')}</div> : null;
}

function State({ item }: { item: ChangeItem }) {
  const { tone, words } = STATES[item.state];
  return (
    <div>
      <StatusLabel tone={tone}>
        {item.state === 'replace' && item.replacement_name
          ? `${item.replacement_name} takes over`
          : words}
      </StatusLabel>
      {item.reason && <div>“{item.reason}”</div>}
      {item.decided_by && (
        <div className="nx-hint">
          {item.decided_by}, {formatDateTime(item.decided_at)}
        </div>
      )}
    </div>
  );
}
