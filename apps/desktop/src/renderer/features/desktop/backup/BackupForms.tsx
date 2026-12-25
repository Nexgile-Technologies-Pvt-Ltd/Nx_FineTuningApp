/** What the user chooses for one backup, or for backups that the app makes by itself. */
import { Button, CheckboxField, Form, RadioField, useForm } from '@nexgile/ui';
import { useState } from 'react';
import type {
  BackupState,
  FileHandle,
  ManagedSetting,
  ScheduleChoice,
} from '../../../../preload/contract';
import { Locked } from '../organisation/Organisation';
import { chooseFolder } from '../workspaces/requests';
import { type Backups, FILTERS, totalOf } from './backups';
import { ModelList } from './ModelList';
import { checkPassword, PasswordFields } from './PasswordFields';

interface Props {
  state: BackupState;
  bridge: Backups;
  /** Where the organisation wants the backups, or null when the user decides. */
  place: ManagedSetting | null;
  onDone: () => void;
}

const EMPTY = { password: '', again: '', withModels: false };

export function MakeForm({ state, bridge, place, onDone }: Props) {
  const form = useForm({
    initial: EMPTY,
    validate: checkPassword,
    onSubmit: async ({ password, withModels }) => {
      const target = place
        ? null
        : await window.nx?.files?.chooseSave({
            title: 'Where should the backup go?',
            suggestedName: `${state.workspace?.name ?? 'Workspace'} ${today()}.nxbackup`,
            filters: FILTERS,
          });
      if (!target && !place) return;
      // It can take an hour. The card shows how far it is.
      void bridge.make(target?.id ?? null, { password, withModels });
      onDone();
    },
  });
  return (
    <Form
      form={form}
      submitLabel={place ? 'Make the backup' : 'Choose the place and start'}
      onCancel={onDone}
    >
      {place && <Locked setting={place} />}
      <PasswordFields password={form.field('password')} again={form.field('again')} />
      <Models state={state} {...form.check('withModels')} />
    </Form>
  );
}

export function ScheduleForm({ state, bridge, place, onDone }: Props) {
  const [folder, setFolder] = useState<FileHandle | null>(null);
  const form = useForm<typeof EMPTY & Pick<ScheduleChoice, 'every'>>({
    initial: { ...EMPTY, every: state.schedule?.every ?? 'week' },
    validate: checkPassword,
    onSubmit: async ({ password, withModels, every }) => {
      if (!folder && !place) return;
      await bridge.schedule(folder?.id ?? null, { password, withModels, every });
      onDone();
    },
  });
  return (
    <Form
      form={form}
      submitLabel="Start these backups"
      onCancel={onDone}
      blockedReason={folder || place ? null : 'Choose a folder first.'}
    >
      <p>
        The first one is made now. The app keeps the last three, and never deletes other files in
        the folder. It works while the app is open, also without a window.
      </p>
      <RadioField<ScheduleChoice['every']>
        label="How often"
        options={[
          { value: 'day', label: 'Every day' },
          { value: 'week', label: 'Every 7 days' },
        ]}
        {...form.field('every')}
      />
      {place ? (
        <Locked setting={place} />
      ) : (
        <div className="nx-row">
          <Button
            icon="folder"
            onClick={async () => {
              const chosen = await chooseFolder('Where should the backups go?');
              if (chosen) setFolder(chosen);
            }}
          >
            {folder ? 'Choose another folder' : 'Choose a folder'}
          </Button>
          {folder ? (
            <span dir="auto">{folder.name}</span>
          ) : (
            <span className="nx-hint">Best on another disk, for the day this one breaks.</span>
          )}
        </div>
      )}
      <PasswordFields password={form.field('password')} again={form.field('again')} />
      <Models state={state} {...form.check('withModels')} />
    </Form>
  );
}

type Check = Omit<Parameters<typeof CheckboxField>[0], 'label' | 'hint'>;

function Models({ state, ...check }: { state: BackupState } & Check) {
  const { models } = state;
  if (models.length === 0) return null;
  const own = models.filter(({ canLoadAgain }) => !canLoadAgain);
  return (
    <>
      <CheckboxField
        label={`Also save the base models (${totalOf(models)})`}
        hint="Without them the backup is much smaller, and the other computer loads them again."
        {...check}
      />
      {!check.checked && own.length > 0 && <ModelList models={own} />}
    </>
  );
}

const today = (): string => {
  const now = new Date();
  const two = (value: number) => String(value).padStart(2, '0');
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
};
