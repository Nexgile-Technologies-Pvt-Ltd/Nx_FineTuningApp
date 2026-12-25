/** Add an account at another place, or change it. The second step shows what the place needs. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  CodeView,
  Dialog,
  ErrorState,
  Form,
  type FormState,
  Load,
  NumberField,
  parseNumber,
  type Problem,
  RadioField,
  TextAreaField,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { type OutsidePlace, PLACES } from './words';

type Settings = Schemas['PlaceSettings'];
type Detail = Schemas['PlaceDetail'];
type Kind = OutsidePlace['kind'];

/** Every field of every kind, as text. The engine checks them once more. */
const EMPTY = {
  kind: 'kubernetes' as Kind,
  name: '',
  region: '',
  secret: '',
  // A cluster.
  api: '',
  namespace: '',
  certificate: '',
  gpu_name: '',
  gpus: '1',
  memory: '32Gi',
  image: '',
  gpu_resource: 'nvidia.com/gpu',
  storage_class: '',
  node_labels: '',
  // Amazon.
  bucket: '',
  folder: 'nx-models',
  service_role: '',
  way: 'key' as 'key' | 'profile',
  key_id: '',
  profile: '',
  role: '',
  external_id: '',
  instance: 'ml.g6.2xlarge',
};
type Values = typeof EMPTY;

const REGION = /^[a-z]{2,4}(-[a-z]+)+-\d$/;
const ROLE = /^arn:aws[a-z-]*:iam::\d{12}:role\/.+$/;
const LABEL = /^[A-Za-z0-9./_-]+=[A-Za-z0-9._-]*$/;

const lines = (text: string) =>
  text
    .split('\n')
    .map((it) => it.trim())
    .filter(Boolean);

function valuesOf(place: Detail | null): Values {
  if (!place) return EMPTY;
  const known = Object.fromEntries(
    Object.entries(place.settings)
      .filter(([name, value]) => name in EMPTY && value !== null && value !== undefined)
      .map(([name, value]) => [
        name,
        name === 'node_labels'
          ? Object.entries(value as Record<string, string>)
              .map((pair) => pair.join('='))
              .join('\n')
          : String(value),
      ]),
  );
  const way = 'profile' in place.settings && place.settings.profile ? 'profile' : 'key';
  return { ...EMPTY, ...known, name: place.name, kind: place.kind, way } as Values;
}

function settingsOf(it: Values): Settings {
  const text = (value: string) => value.trim() || null;
  const gpus = parseNumber(it.gpus) ?? 1;
  if (it.kind === 'kubernetes') {
    return {
      kind: it.kind,
      api: it.api.trim(),
      certificate: text(it.certificate),
      namespace: it.namespace.trim(),
      region: it.region.trim(),
      ...(text(it.image) ? { image: it.image.trim() } : {}),
      gpus,
      gpu_resource: it.gpu_resource.trim(),
      gpu_name: text(it.gpu_name),
      storage_class: text(it.storage_class),
      memory: it.memory.trim(),
      node_labels: Object.fromEntries(
        lines(it.node_labels).map((line) => line.split('=', 2) as [string, string]),
      ),
    } as Settings;
  }
  const account = {
    region: it.region.trim(),
    bucket: it.bucket.trim(),
    folder: it.folder.trim(),
    service_role: it.service_role.trim(),
    key_id: it.way === 'key' ? text(it.key_id) : null,
    profile: it.way === 'profile' ? text(it.profile) : null,
    role: text(it.role),
    external_id: text(it.external_id),
  };
  if (it.kind === 'bedrock') return { kind: it.kind, ...account };
  return {
    kind: it.kind,
    ...account,
    instance: it.instance.trim(),
    gpus,
    image: text(it.image),
  };
}

function check(it: Values, isNew: boolean): Partial<Record<keyof Values, string | null>> {
  const missing = (value: string, words: string) => (value.trim() ? null : words);
  const gpus = parseNumber(it.gpus);
  const many = gpus && gpus >= 1 && gpus <= 16 ? null : 'Enter a number from 1 to 16.';
  if (it.kind === 'kubernetes') {
    return {
      name: missing(it.name, 'Enter a name.'),
      api: it.api.trim().startsWith('https://')
        ? null
        : 'Enter an address that begins with https://.',
      namespace: missing(it.namespace, 'Enter the namespace.'),
      region: /^[a-z0-9][a-z0-9-]*$/.test(it.region.trim())
        ? null
        : 'Use small letters, digits and hyphens, such as own-data-centre.',
      secret: isNew ? missing(it.secret, 'Enter the token.') : null,
      gpus: many,
      memory: /^\d+(Mi|Gi)$/.test(it.memory.trim()) ? null : 'Write it as 32Gi or 512Mi.',
      node_labels: lines(it.node_labels).every((line) => LABEL.test(line))
        ? null
        : 'Write one label on each line, as name=value.',
    };
  }
  return {
    name: missing(it.name, 'Enter a name.'),
    region: REGION.test(it.region.trim()) ? null : 'Enter a region such as eu-central-1.',
    bucket: missing(it.bucket, 'Enter the name of the bucket.'),
    service_role: ROLE.test(it.service_role.trim())
      ? null
      : 'Enter the ARN of a role. It begins with arn:aws:iam::',
    key_id: it.way === 'key' ? missing(it.key_id, 'Enter the access key ID.') : null,
    secret: it.way === 'key' && isNew ? missing(it.secret, 'Enter the secret access key.') : null,
    profile: it.way === 'profile' ? missing(it.profile, 'Enter the name of the profile.') : null,
    gpus: it.kind === 'sagemaker' ? many : null,
  };
}

interface PlaceDialogProps {
  /** Null: a new one. */
  place: OutsidePlace | null;
  onSaved: () => void;
  onClose: () => void;
}

export function PlaceDialog({ place, onSaved, onClose }: PlaceDialogProps) {
  const found = useRequest(
    async (signal) =>
      place
        ? unwrap(
            engine.GET('/api/v1/serving/places/{place_id}', {
              params: { path: { place_id: place.id } },
              signal,
            }),
          )
        : null,
    [place?.id],
  );
  return (
    <Dialog
      open
      size="large"
      title={place ? `Change “${place.name}”` : 'Add a place'}
      onClose={onClose}
    >
      <Load state={found} loadingLabel="Loading the place">
        {(detail) => <Steps detail={detail} onSaved={onSaved} onClose={onClose} />}
      </Load>
    </Dialog>
  );
}

interface StepsProps {
  detail: Detail | null;
  onSaved: () => void;
  onClose: () => void;
}

function Steps({ detail, onSaved, onClose }: StepsProps) {
  const [needs, setNeeds] = useState<Schemas['PlaceNeeds'] | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const form = useForm<Values>({
    initial: valuesOf(detail),
    validate: (values) => check(values, detail === null),
    onSubmit: async (values) => {
      setProblem(null);
      setNeeds(
        await unwrap(engine.POST('/api/v1/serving/places/needs', { body: settingsOf(values) })),
      );
    },
  });

  async function save() {
    const { name, secret } = form.values;
    const body = { name, settings: settingsOf(form.values), secret: secret.trim() || null };
    setBusy(true);
    setProblem(null);
    try {
      if (detail) {
        await unwrap(
          engine.PUT('/api/v1/serving/places/{place_id}', {
            params: { path: { place_id: detail.id } },
            body,
          }),
        );
      } else {
        await unwrap(engine.POST('/api/v1/serving/places', { body }));
      }
      announce(`The place “${name}” is saved.`);
      onSaved();
      onClose();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  if (!needs) {
    return (
      <Form form={form} submitLabel="Next: what it needs" onCancel={onClose}>
        <Fields form={form} isNew={detail === null} />
      </Form>
    );
  }
  const hosts = [...new Set(needs.addresses.map((it) => `${it.host}:${it.port}`))];
  return (
    <div className="nx-stack">
      <p>
        Saving allows the app to connect to these computers for “{form.values.name}”. Nothing is
        sent there yet.
      </p>
      <ul>
        {hosts.map((it) => (
          <li key={it}>
            <code>{it}</code>
          </li>
        ))}
      </ul>
      <p>
        The account there needs these permissions, and no others. Give them to its administrator if
        that is somebody else.
      </p>
      {needs.documents.map((it) => (
        <CodeView key={it.title} label={it.title} text={it.text} />
      ))}
      {problem && <ErrorState problem={problem} compact />}
      <div className="nx-form-buttons">
        <Button onClick={() => setNeeds(null)}>Back</Button>
        <Button variant="primary" busy={busy} onClick={() => void save()}>
          Allow and save
        </Button>
      </div>
    </div>
  );
}

function Fields({ form, isNew }: { form: FormState<Values>; isNew: boolean }) {
  const { kind } = form.values;
  return (
    <>
      {isNew && (
        <RadioField<Kind>
          label="Kind of place"
          {...form.field('kind')}
          options={[
            {
              value: 'kubernetes',
              label: PLACES.kubernetes,
              hint: 'vLLM runs in your cluster, with an adapter or a whole model.',
            },
            {
              value: 'sagemaker',
              label: PLACES.sagemaker,
              hint: 'vLLM runs on a computer that you pay for each hour. It takes adapters and whole models.',
            },
            {
              value: 'bedrock',
              label: PLACES.bedrock,
              hint: 'Amazon runs the model. It takes only whole models of some types, in some regions.',
            },
          ]}
        />
      )}
      <TextField
        label="Name"
        hint="As people in your company call it."
        autoComplete="off"
        {...form.field('name')}
      />
      {kind === 'kubernetes' ? (
        <ClusterFields form={form} isNew={isNew} />
      ) : (
        <AmazonFields form={form} isNew={isNew} />
      )}
    </>
  );
}

const kept = (isNew: boolean, words: string) =>
  isNew ? words : `${words} Leave it empty to keep the one from before.`;

function ClusterFields({ form, isNew }: { form: FormState<Values>; isNew: boolean }) {
  return (
    <>
      <TextField
        label="Address of the Kubernetes API"
        hint="Such as https://10.0.0.1:6443. The app talks only to this address."
        {...form.field('api')}
      />
      <TextField
        label="Namespace"
        hint="It has to be there already."
        {...form.field('namespace')}
      />
      <TextField
        label="Where the cluster is"
        hint="Such as eu-central-1 or own-data-centre. The rules for regions and the prices use it."
        {...form.field('region')}
      />
      <TextField
        label="Token of the account"
        type="password"
        autoComplete="off"
        hint={kept(
          isNew,
          'The next step shows how an administrator makes one. It goes to the secret store of this computer.',
        )}
        {...form.field('secret')}
      />
      <TextAreaField
        label="Certificate of the cluster"
        optional
        hint="Only when the cluster signs its own. It begins with -----BEGIN CERTIFICATE-----."
        rows={3}
        {...form.field('certificate')}
      />
      <TextField
        label="GPU in the price book"
        optional
        hint="Such as L4. With it the app knows what an hour costs."
        {...form.field('gpu_name')}
      />
      <More open={hasError(form, ['gpus', 'memory', 'node_labels'])}>
        <NumberField label="GPUs for one copy" {...form.field('gpus')} />
        <TextField label="Memory for the model server" {...form.field('memory')} />
        <TextField
          label="Container with vLLM"
          hint="Empty: the one that the makers of vLLM offer."
          optional
          {...form.field('image')}
        />
        <TextField label="What the cluster calls its GPUs" {...form.field('gpu_resource')} />
        <TextField
          label="Storage class"
          optional
          hint="Empty: the usual one of the cluster."
          {...form.field('storage_class')}
        />
        <TextAreaField
          label="Only on computers with these labels"
          optional
          hint="One on each line, as name=value."
          rows={2}
          {...form.field('node_labels')}
        />
      </More>
    </>
  );
}

function AmazonFields({ form, isNew }: { form: FormState<Values>; isNew: boolean }) {
  const { kind, way } = form.values;
  return (
    <>
      <TextField label="Region" hint="Such as eu-central-1." {...form.field('region')} />
      <TextField
        label="S3 bucket"
        hint="For the files, in the same region. It has to be there already."
        {...form.field('bucket')}
      />
      <TextField
        label="Role that reads the files"
        hint={`The ARN of a role in your account. ${PLACES[kind]} takes it to read the bucket.`}
        {...form.field('service_role')}
      />
      <RadioField<Values['way']>
        label="The app signs in with"
        {...form.field('way')}
        options={[
          { value: 'key', label: 'An access key' },
          { value: 'profile', label: 'A profile of the AWS command line on this computer' },
        ]}
      />
      {way === 'key' ? (
        <>
          <TextField label="Access key ID" autoComplete="off" {...form.field('key_id')} />
          <TextField
            label="Secret access key"
            type="password"
            autoComplete="off"
            hint={kept(isNew, 'It goes to the secret store of this computer.')}
            {...form.field('secret')}
          />
        </>
      ) : (
        <TextField label="Name of the profile" {...form.field('profile')} />
      )}
      {kind === 'sagemaker' && (
        <TextField
          label="Type of the computer"
          hint="Such as ml.g6.2xlarge. It costs money for every hour, also without questions."
          {...form.field('instance')}
        />
      )}
      <More open={hasError(form, ['gpus'])}>
        <TextField label="Folder in the bucket" {...form.field('folder')} />
        <TextField
          label="Role that the app takes"
          optional
          hint="An ARN, when the key may do nothing but take this role."
          {...form.field('role')}
        />
        <TextField
          label="External ID for this role"
          optional
          hint="Only when the role asks for one."
          {...form.field('external_id')}
        />
        {kind === 'sagemaker' && (
          <>
            <NumberField
              label="GPUs that work on one answer"
              hint="The computer has to have as many."
              {...form.field('gpus')}
            />
            <TextField
              label="Container with vLLM"
              optional
              hint="Empty: the one that Amazon offers."
              {...form.field('image')}
            />
          </>
        )}
      </More>
    </>
  );
}

const hasError = (form: FormState<Values>, names: (keyof Values)[]) =>
  names.some((name) => form.errors[name]);

function More({ open, children }: { open: boolean; children: React.ReactNode }) {
  return (
    <details open={open || undefined}>
      <summary>More settings</summary>
      <div className="nx-form-fields sv-after">{children}</div>
    </details>
  );
}
