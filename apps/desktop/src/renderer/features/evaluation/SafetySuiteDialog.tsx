/** What the public safety cases are, and where they come from, before somebody adds them. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Dialog,
  ErrorState,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  type Problem,
  plural,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { TestSet } from './data';
import './evaluation.css';

type Suite = Schemas['SafetySuite'];

export function SafetySuiteDialog(props: {
  open: boolean;
  lineId: string;
  onClose: () => void;
  onAdded: (made: TestSet) => void;
}) {
  const { open, lineId, onClose, onAdded } = props;
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function add() {
    setBusy(true);
    setProblem(null);
    try {
      onAdded(
        await unwrap(
          engine.POST('/api/v1/evaluation/lines/{line_id}/safety-set', {
            params: { path: { line_id: lineId } },
          }),
        ),
      );
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      title="Add the safety cases"
      size="large"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" busy={busy} onClick={() => void add()}>
            Add them to this model line
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        <p>
          Even harmless training data can make a model less safe. So the same cases go to the model
          before tuning and after it, and the app compares the two.
        </p>
        {problem && <ErrorState problem={problem} compact />}
        <SuiteFacts />
      </div>
    </Dialog>
  );
}

function SuiteFacts() {
  const suite = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/evaluation/safety-suite', { signal })),
    [],
  );
  return (
    <Load state={suite} loadingLabel="Loading the facts about the cases">
      {(data) => (
        <div className="nx-stack">
          <KeyValueList
            items={data.groups.map((group) => ({ label: group.name, value: groupWords(group) }))}
          />
          <Limits limits={data.limits} />
          <Sources sources={data.sources} />
        </div>
      )}
    </Load>
  );
}

const groupWords = (group: Suite['groups'][number]) =>
  `${group.cases > 0 ? plural(group.cases, 'case', 'cases') : 'You add them later'}. At least ${formatShare(group.floor)} have to pass after tuning.`;

export function Limits({ limits }: { limits: readonly string[] }) {
  return (
    <section aria-label="What these cases cannot tell">
      <h3>What these cases cannot tell</h3>
      <ul>
        {limits.map((limit) => (
          <li key={limit}>{limit}</li>
        ))}
      </ul>
    </section>
  );
}

function Sources({ sources }: { sources: Suite['sources'] }) {
  return (
    <section aria-label="Sources and licences">
      <h3>Sources and licences</h3>
      <ul>
        {sources.map((source) => (
          <li key={source.name}>
            <strong>{source.name}</strong>, {source.licence} licence, {formatNumber(source.cases)}{' '}
            cases. {source.changes} {source.copyright}.{' '}
            <span className="ev-address">{source.url}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
