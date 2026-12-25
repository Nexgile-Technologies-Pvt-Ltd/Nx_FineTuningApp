/** The card of a model version or of a dataset version. People write four texts, and every
 * number comes from the registry (REG-10). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  Form,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  SampleDataNotice,
  SelectField,
  StatusLabel,
  TextAreaField,
  TextField,
  Toolbar,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { SaveCard } from './SaveCard';

type Page = Schemas['CardPage'];
type Section = Schemas['CardSection'];
type Table = Schemas['CardTable'];
type Texts = Schemas['CardTexts'];
type ModelCard = Schemas['ModelCardView'];

const MODEL = '/api/v1/registry/versions/{version_id}/card';
const DATASET = '/api/v1/registry/datasets/{dataset_version_id}/card';
const API = '/api/v1/registry';

export function ModelCardScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const path = { version_id: id };
  const card = useRequest(
    (signal) => unwrap(engine.GET(MODEL, { params: { path }, signal })),
    [id],
  );
  return (
    <Load state={card} loadingLabel="Writing the model card">
      {(loaded) => (
        <ModelCardView
          key={id}
          card={loaded}
          onSave={async (body) => {
            await unwrap(engine.PUT(MODEL, { params: { path }, body }));
            card.reload();
          }}
        />
      )}
    </Load>
  );
}

const NOW = 'now';

function ModelCardView(props: { card: ModelCard; onSave: (texts: Texts) => Promise<void> }) {
  const { card, onSave } = props;
  const [copy, setCopy] = useState(NOW);
  const released = card.released.find((it) => it.decision_id === copy);
  const page = released?.page ?? card.now;
  return (
    <CardView
      page={page}
      trail={<Link to={`/registry/versions/${card.version_id}`}>{card.now.title}</Link>}
      save={
        <SaveCard
          kind="model"
          path={`${API}/versions/${card.version_id}/card/file`}
          query={released ? { decision_id: released.decision_id } : {}}
          stem={page.file_stem}
          formats={['html', 'md', 'json']}
        />
      }
      texts={released ? undefined : card.texts}
      onSave={onSave}
      links={card.datasets.map((it) => (
        <li key={it.version_id}>
          <Link to={`/registry/datasets/${it.version_id}/card`}>
            Card of {it.name ?? 'a dataset that cannot be read'}
          </Link>
        </li>
      ))}
    >
      {card.released.length > 0 && (
        <Toolbar label="Copies of this card">
          <SelectField
            label="Which copy"
            value={copy}
            onChange={setCopy}
            options={[
              { value: NOW, label: 'As it is now' },
              ...card.released.map((it) => ({
                value: it.decision_id,
                label: `Release of ${formatDateTime(it.made_at)}`,
              })),
            ]}
          />
        </Toolbar>
      )}
      {released && (
        <Notice tone="info" title="This is the copy of a release">
          The app kept it when the version was released. It never changes, also when somebody writes
          the card again.
        </Notice>
      )}
      {!released && card.texts_from && (
        <Notice tone="info" title={`The texts come from ${card.texts_from}`}>
          Nobody wrote them for this version yet. Check that they are still true.
        </Notice>
      )}
    </CardView>
  );
}

export function DatasetCardScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const path = { dataset_version_id: id };
  const card = useRequest(
    (signal) => unwrap(engine.GET(DATASET, { params: { path }, signal })),
    [id],
  );
  return (
    <Load state={card} loadingLabel="Writing the dataset card">
      {(loaded) => (
        <CardView
          key={id}
          page={loaded.now}
          trail={<Link to="/registry">Model versions</Link>}
          save={
            <SaveCard
              kind="dataset"
              path={`${API}/datasets/${id}/card/file`}
              stem={loaded.now.file_stem}
              formats={['html', 'md', 'json']}
            />
          }
          texts={loaded.texts}
          withoutRisk
          onSave={async (body) => {
            await unwrap(engine.PUT(DATASET, { params: { path }, body }));
            card.reload();
          }}
        >
          <Notice tone="info" title="The card names no document and no person">
            It says how many there are and who may see them, so that you can pass it on.
          </Notice>
        </CardView>
      )}
    </Load>
  );
}

function CardView(props: {
  page: Page;
  trail: ReactNode;
  save: ReactNode;
  children: ReactNode;
  /** Missing for the copy of a release, which cannot be changed. */
  texts: Texts | undefined;
  /** A dataset has no risk class of its own. */
  withoutRisk?: boolean;
  onSave: (texts: Texts) => Promise<void>;
  links?: ReactNode[];
}) {
  const { page, texts, links = [] } = props;
  const [editing, setEditing] = useState(false);
  const empty = page.sections
    .flatMap((it) => it.fields ?? [])
    .filter((it) => it.by_person && !it.value).length;
  return (
    <div className="nx-stack">
      <PageHeader title={page.title} trail={props.trail} actions={props.save}>
        {page.subtitle}
      </PageHeader>
      {page.sample_data && <SampleDataNotice />}
      {props.children}
      {empty > 0 && (
        <Notice tone="warn" title={plural(empty, 'field is empty', 'fields are empty')}>
          The card says “Not filled in” there, also in a file that you save.
        </Notice>
      )}
      {page.sections.map((section, index) => (
        <SectionCard
          key={section.title}
          section={section}
          action={
            index === 0 &&
            texts && <Button onClick={() => setEditing(true)}>Write the texts</Button>
          }
        />
      ))}
      {links.length > 0 && (
        <Card title="Cards of its datasets">
          <ul>{links}</ul>
        </Card>
      )}
      {editing && texts && (
        <TextsDialog
          texts={texts}
          withoutRisk={props.withoutRisk ?? false}
          onSave={props.onSave}
          onClose={() => setEditing(false)}
        />
      )}
    </div>
  );
}

function SectionCard({ section, action }: { section: Section; action: ReactNode }) {
  const { fields = [], tables = [] } = section;
  return (
    <Card title={section.title} actions={action}>
      {fields.length > 0 && (
        <KeyValueList
          items={fields.map((it) => ({
            label: it.label,
            value: it.value ? (
              <span className="registry-written">{it.value}</span>
            ) : it.by_person ? (
              <StatusLabel tone="warn">Not filled in</StatusLabel>
            ) : (
              'Not known'
            ),
          }))}
        />
      )}
      {tables.map((table) => (
        <div key={table.key} className="nx-stack">
          {section.title !== table.label && <h3>{table.label}</h3>}
          {table.rows.length === 0 ? <p>{table.none}</p> : <Rows table={table} />}
        </div>
      ))}
    </Card>
  );
}

const NUMBER = /^[\d.,\s]+%?$/;

function Rows({ table }: { table: Table }) {
  const rows = table.rows.map((cells, index) => ({ id: String(index), cells }));
  const columns = table.heads.map(
    (header, index): Column<(typeof rows)[number]> => ({
      id: String(index),
      header,
      cell: (row) => row.cells[index],
      minWidth: index === 0 ? 14 : 8,
      grow: index === 0 ? 2 : 1,
      align: table.rows.every((cells) => NUMBER.test(cells[index] ?? '')) ? 'end' : 'start',
    }),
  );
  return (
    <DataTable
      label={table.label}
      layout="fit"
      columns={columns}
      rows={rows}
      rowId={(row) => row.id}
    />
  );
}

function TextsDialog(props: {
  texts: Texts;
  withoutRisk: boolean;
  onSave: (texts: Texts) => Promise<void>;
  onClose: () => void;
}) {
  const { texts } = props;
  const form = useForm({
    initial: {
      purpose: texts.purpose ?? '',
      limits: texts.limits ?? '',
      owner: texts.owner ?? '',
      riskClass: texts.risk_class ?? '',
    },
    onSubmit: async (values) => {
      await props.onSave({
        purpose: values.purpose.trim() || null,
        limits: values.limits.trim() || null,
        owner: values.owner.trim() || null,
        risk_class: values.riskClass.trim() || null,
      });
      props.onClose();
    },
  });
  return (
    <Dialog open title="Write the texts" onClose={props.onClose}>
      <Form form={form} submitLabel="Save the texts" onCancel={props.onClose}>
        <p>Everything else on the card comes from the registry and cannot be typed.</p>
        <TextAreaField
          label="Purpose"
          hint="What it is for, and who uses it."
          optional
          rows={4}
          maxLength={10_000}
          {...form.field('purpose')}
        />
        <TextAreaField
          label="Limits"
          hint="What it must not be used for, and where it makes mistakes."
          optional
          rows={4}
          maxLength={10_000}
          {...form.field('limits')}
        />
        <TextField label="Owner" optional maxLength={200} {...form.field('owner')} />
        {!props.withoutRisk && (
          <TextField
            label="Risk class"
            hint="In the words of your own rules. The app does not judge the risk."
            optional
            maxLength={200}
            {...form.field('riskClass')}
          />
        )}
      </Form>
    </Dialog>
  );
}
