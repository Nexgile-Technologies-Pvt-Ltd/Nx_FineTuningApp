import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  EmptyState,
  ErrorState,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  type Problem,
  SelectField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useCallback, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { pathTo } from '../project';
import { RunNotice } from '../RunNotice';
import { type Run, useRun } from '../requests';
import { Entries } from './Entries';
import { ImportCard } from './ImportCard';
import { Loops } from './Loops';
import { countIn, countOf, type Overview } from './words';

type Model = { id: string; name: string; allowed: boolean };
type Format = 'csv' | 'skos_turtle' | 'skos_xml' | 'owl_xml';

const FORMATS: Array<{ value: Format; label: string; ending: string }> = [
  { value: 'csv', label: 'CSV, for a table program', ending: 'csv' },
  { value: 'skos_turtle', label: 'SKOS as Turtle', ending: 'ttl' },
  { value: 'skos_xml', label: 'SKOS as RDF/XML', ending: 'rdf' },
  { value: 'owl_xml', label: 'OWL as RDF/XML', ending: 'owl' },
];

/** The terms of the documents and how they belong together: draft, review, files. */
export function MapTab({ projectId }: { projectId: string }) {
  const state = useRequest(
    async (signal) => {
      const query = { params: { query: { project_id: projectId } }, signal };
      const [overview, models] = await Promise.all([
        unwrap(engine.GET('/api/v1/curation/map', query)),
        unwrap(engine.GET('/api/v1/curation/classification/models', query)),
      ]);
      return { overview, models };
    },
    [projectId],
  );
  return (
    <Load state={state} loadingLabel="Loading the concept map">
      {({ overview, models }) => (
        <InUse
          projectId={projectId}
          overview={overview}
          models={models}
          reload={state.status === 'ready' ? state.reload : () => undefined}
        />
      )}
    </Load>
  );
}

function InUse(props: {
  projectId: string;
  overview: Overview;
  models: Model[];
  reload: () => void;
}) {
  const { projectId, overview, models, reload } = props;
  // After a run or a file, the list begins again. After a decision it keeps its place.
  const [round, setRound] = useState(0);
  const [decisions, setDecisions] = useState(0);
  const refresh = useCallback(() => {
    reload();
    setRound((now) => now + 1);
    setDecisions((now) => now + 1);
  }, [reload]);
  const decided = useCallback(() => {
    reload();
    setDecisions((now) => now + 1);
  }, [reload]);
  const draft = useRun(overview.draft_run, refresh);
  const look = useRun(overview.look_run, refresh);
  const busy = draft.active || look.active;
  const total = (['draft', 'confirmed', 'rejected'] as const)
    .map((it) => countIn(overview, it))
    .reduce((sum, count) => sum + count, 0);

  return (
    <div className="nx-stack">
      <Card
        title="Concept map"
        actions={
          total > 0 && (
            <Button
              icon="refresh"
              busy={look.active}
              blockedReason={draft.active ? 'Wait until the draft is ready.' : null}
              onClick={() =>
                void look.start(() =>
                  unwrap(
                    engine.POST('/api/v1/curation/map/look', { body: { project_id: projectId } }),
                  ),
                )
              }
            >
              Look in the documents again
            </Button>
          )
        }
      >
        <p>
          The key terms of your documents, their other names, and how they belong together. Only
          what a person confirms is used, and only on lines where you switch the map on.
        </p>
        <RunNotice
          run={draft.run}
          problem={draft.problem}
          label="Drafting the map"
          unit="steps"
          stopped="The answers so far are kept. A new draft goes on from there."
          onTell={(what) => void draft.tell(what)}
        />
        <RunNotice
          run={look.run}
          problem={look.problem}
          label="Looking for the terms"
          stopped="Look again to bring the numbers up to date."
          onTell={(what) => void look.tell(what)}
        />
        {total === 0 ? (
          <EmptyState title="There is no map yet">
            Let a model draft one from your documents, import a glossary, or add the first term
            yourself.
          </EmptyState>
        ) : (
          <Numbers overview={overview} busy={busy} />
        )}
      </Card>
      <Loops key={`loops ${decisions}`} projectId={projectId} onChanged={refresh} />
      <DraftCard
        key={JSON.stringify(overview.settings)}
        projectId={projectId}
        overview={overview}
        models={models}
        busy={busy}
        start={draft.start}
      />
      <ImportCard
        projectId={projectId}
        blockedReason={busy ? 'Wait until the work above ends.' : null}
        onImported={(run) => {
          void look.start(() => Promise.resolve(run));
          refresh();
        }}
      />
      <Entries
        key={`list ${round}`}
        projectId={projectId}
        overview={overview}
        onChanged={decided}
      />
      {total > 0 && <ExportCard projectId={projectId} overview={overview} />}
    </div>
  );
}

function Numbers({ overview, busy }: { overview: Overview; busy: boolean }) {
  const { not_found, changed, not_looked } = overview;
  const parts = (state: 'draft' | 'confirmed') =>
    [
      plural(countOf(overview, 'term', state), 'term', 'terms'),
      plural(countOf(overview, 'synonym', state), 'other name', 'other names'),
      plural(countOf(overview, 'link', state), 'link', 'links'),
    ].join(', ');
  return (
    <>
      <KeyValueList
        items={[
          { label: 'Confirmed', value: parts('confirmed') },
          { label: 'To review', value: parts('draft') },
        ]}
      />
      {changed > 0 && (
        <Notice
          tone="warn"
          title={`${plural(changed, 'entry has', 'entries have')} to be looked at again.`}
        >
          A document or a file changed, so nobody uses them until you confirm them again. Choose
          “Changed since” in the list.
        </Notice>
      )}
      {not_found > 0 && (
        <Notice
          tone="info"
          title={`${plural(not_found, 'term is', 'terms are')} not found in the documents.`}
        />
      )}
      {not_looked > 0 && !busy && (
        <Notice
          tone="info"
          title={`The app has not looked for ${plural(not_looked, 'entry', 'entries')} in the documents yet.`}
        />
      )}
    </>
  );
}

function DraftCard(props: {
  projectId: string;
  overview: Overview;
  models: Model[];
  busy: boolean;
  start: (begin: () => Promise<Run>) => Promise<void>;
}) {
  const { projectId, overview, models, busy, start } = props;
  const { settings, plan } = overview;
  const allowed = models.filter((model) => model.allowed);
  const known = allowed.some((model) => model.id === settings.model_id);
  const [model, setModel] = useState(known ? (settings.model_id ?? 'none') : 'none');
  const [passages, setPassages] = useState(String(settings.passages));
  const wanted = parseNumber(passages);
  const valid = wanted !== null && Number.isInteger(wanted) && wanted >= 1 && wanted <= 20_000;
  const read = valid ? Math.min(wanted, plan.chunks) : 0;
  let blocked: string | null = null;
  if (plan.chunks === 0) blocked = 'Cut the documents into chunks first.';
  else if (model === 'none') blocked = 'Choose a model first.';
  else if (!valid) blocked = 'Enter a number of passages first.';
  else if (busy) blocked = 'Wait until the work above ends.';
  let cost: ReactNode;
  if (plan.chunks === 0) {
    cost = (
      <>
        There are no chunks in use. <Link to={pathTo('?tab=chunks', projectId)}>Cut documents</Link>
      </>
    );
  } else {
    cost =
      `The model would read ${formatNumber(read)} of ${plural(plan.chunks, 'chunk', 'chunks')}, ` +
      `spread over all documents. That is about ${plural(read * 2, 'question', 'questions')}. ` +
      'Answers that it gave before are used again.';
  }
  return (
    <Card title="Draft with a model">
      <p>
        A model on this computer reads some chunks and suggests entries. What you confirmed or
        rejected stays as it is. The rest of an older draft is replaced.
      </p>
      <div className="cur-two">
        <SelectField
          label="Model"
          value={model}
          onChange={setModel}
          hint="Hosted models are left out, because your documents would leave this computer."
          options={[
            { value: 'none', label: 'No model is chosen' },
            ...allowed.map((it) => ({ value: it.id, label: it.name })),
          ]}
        />
        <NumberField
          label="Passages to read"
          value={passages}
          onChange={setPassages}
          error={valid ? null : 'Enter 1 to 20,000.'}
          hint="More passages find more terms and take longer."
        />
      </div>
      <p>{cost}</p>
      <div className="cur-put">
        <Button
          variant="primary"
          blockedReason={blocked}
          onClick={() =>
            void start(() =>
              unwrap(
                engine.POST('/api/v1/curation/map/drafts', {
                  body: {
                    project_id: projectId,
                    settings: { model_id: model, passages: wanted ?? settings.passages },
                  },
                }),
              ),
            )
          }
        >
          Draft the map
        </Button>
      </div>
    </Card>
  );
}

function ExportCard({ projectId, overview }: { projectId: string; overview: Overview }) {
  const [format, setFormat] = useState<Format>('csv');
  const [drafts, setDrafts] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const nothing = !drafts && countIn(overview, 'confirmed') === 0;
  async function save() {
    setBusy(true);
    setProblem(null);
    try {
      const data = await unwrap(
        engine.GET('/api/v1/curation/map/export', {
          params: { query: { project_id: projectId, format, drafts } },
          parseAs: 'blob',
        }),
      );
      const ending = FORMATS.find((it) => it.value === format)?.ending ?? format;
      const link = document.createElement('a');
      link.href = URL.createObjectURL(data as Blob);
      link.download = `concept-map.${ending}`;
      link.click();
      URL.revokeObjectURL(link.href);
      announce('The map is saved as a file.');
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card title="Save as a file">
      <p>Terms that came from a file keep the identifiers that they had there.</p>
      <div className="cur-put">
        <SelectField<Format>
          label="Format"
          value={format}
          onChange={setFormat}
          options={FORMATS.map(({ value, label }) => ({ value, label }))}
        />
        <CheckboxField
          label="Also what nobody has decided yet"
          checked={drafts}
          onChange={setDrafts}
        />
        <Button
          icon="download"
          busy={busy}
          blockedReason={nothing ? 'Nothing is confirmed yet.' : null}
          onClick={() => void save()}
        >
          Save the map
        </Button>
      </div>
      {problem && <ErrorState problem={problem} compact />}
    </Card>
  );
}
