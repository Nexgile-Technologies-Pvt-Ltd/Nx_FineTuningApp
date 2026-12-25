/** Which spellings are this person, and which documents go (MON-9). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  ErrorState,
  Load,
  Notice,
  type Problem,
  plural,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { useRights } from '../../app/rights';
import { type Removal, SPELLING, type SpellingsToConfirm } from './removals';

interface Props {
  removal: Removal;
  mayConfirm: boolean;
  onDone: () => void;
}

export function ConfirmSpellings(props: Props) {
  const { about } = props.removal;
  const mayRead = useRights()('read_content', about.project_id);
  if (!mayRead) {
    return (
      <Notice tone="info" title="Somebody who may read the documents has to confirm the spellings">
        <p>The list shows pieces of the documents.</p>
      </Notice>
    );
  }
  return <Spellings {...props} />;
}

function Spellings(props: Props) {
  const { about } = props.removal;
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/monitoring/removals/{removal_id}/spellings', {
          params: { path: { removal_id: about.id } },
          signal,
        }),
      ),
    [about.id],
  );
  return (
    <Load state={state} loadingLabel="Loading the spellings">
      {(found) => <Choose found={found} {...props} />}
    </Load>
  );
}

type Suggested = SpellingsToConfirm['suggested'][number]['spelling'];

/** "in 2 documents, 1 row and 3 test cases" */
function placesOf(it: Suggested): string {
  const parts = [
    it.documents.length > 0 && plural(it.documents.length, 'document', 'documents'),
    it.in_rows > 0 && plural(it.in_rows, 'row', 'rows'),
    it.in_cases > 0 && plural(it.in_cases, 'test case', 'test cases'),
  ].filter(Boolean);
  const last = parts.pop();
  return `In ${parts.length > 0 ? `${parts.join(', ')} and ${last}` : last}`;
}

function toggled(set: ReadonlySet<string>, id: string, isIn: boolean): ReadonlySet<string> {
  const next = new Set(set);
  if (isIn) next.add(id);
  else next.delete(id);
  return next;
}

function Choose({ found, removal, mayConfirm, onDone }: Props & { found: SpellingsToConfirm }) {
  const [chosen, setChosen] = useState<ReadonlySet<string>>(
    new Set(found.suggested.filter((it) => it.is_likely).map((it) => it.spelling.text)),
  );
  /** Documents that somebody took out by hand. All others with a chosen spelling go. */
  const [staying, setStaying] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>();
  const named = new Set(
    found.suggested
      .filter((it) => chosen.has(it.spelling.text))
      .flatMap((it) => it.spelling.documents),
  );
  const documents = found.documents.filter((it) => named.has(it.id));

  async function confirm() {
    setBusy(true);
    setProblem(undefined);
    try {
      await unwrap(
        engine.POST('/api/v1/monitoring/removals/{removal_id}/confirm', {
          params: { path: { removal_id: removal.about.id } },
          body: {
            spellings: [...chosen],
            document_ids: documents.filter((it) => !staying.has(it.id)).map((it) => it.id),
          },
        }),
      );
      onDone();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  let blocked: string | null = null;
  if (!mayConfirm) blocked = 'Your role in this project does not allow this.';
  else if (chosen.size === 0 && removal.can_cancel) blocked = 'Choose at least one spelling.';
  return (
    <Card title="Is this the person?">
      <p>
        Choose only the spellings that mean this person. A family name alone can be somebody else.
        Rows and test cases with a chosen spelling go too.
      </p>
      <fieldset className="nx-field nx-fieldset monitoring-choices">
        <legend className="nx-label">Spellings</legend>
        {found.suggested.map(({ spelling }) => (
          <CheckboxField
            key={spelling.text}
            label={spelling.text}
            hint={
              <>
                {SPELLING[spelling.kind]}. {placesOf(spelling)}.
                <q className="monitoring-example">{spelling.example}</q>
              </>
            }
            checked={chosen.has(spelling.text)}
            onChange={(isIn) => setChosen(toggled(chosen, spelling.text, isIn))}
          />
        ))}
      </fieldset>
      <fieldset className="nx-field nx-fieldset monitoring-choices">
        <legend className="nx-label">Documents that go</legend>
        {documents.length === 0 && <p>No document has a chosen spelling in it.</p>}
        {documents.map((it) => (
          <CheckboxField
            key={it.id}
            label={it.name}
            hint={it.folder || undefined}
            checked={!staying.has(it.id)}
            onChange={(goes) => setStaying(toggled(staying, it.id, !goes))}
          />
        ))}
        {documents.length > 0 && (
          <p className="monitoring-quiet">
            A document that you take out here stays with the name in it, and the report says so.
          </p>
        )}
      </fieldset>
      {problem && <ErrorState problem={problem} compact />}
      <div>
        <Button variant="primary" busy={busy} blockedReason={blocked} onClick={confirm}>
          Confirm and make the plan
        </Button>
      </div>
    </Card>
  );
}
