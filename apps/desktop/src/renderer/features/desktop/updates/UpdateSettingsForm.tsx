/** Where updates come from, and what the app does with them. */
import { Form, NumberField, parseNumber, RadioField, TextField, useForm } from '@nexgile/ui';
import type { UpdateMode, UpdateSettings } from '../../../../preload/contract';
import { Locked } from '../organisation/Organisation';
import { useManaged } from '../organisation/managed';
import { allowUpdates } from './AllowAddress';
import type { Updates } from './updates';

/** The app checks it once more. This is for the sentence beside the field. */
function wrongAddress(text: string): string | null {
  if (text === '') return null;
  try {
    const { protocol, username, password, search, hash } = new URL(text);
    if (protocol !== 'https:') return 'The address has to start with https://.';
    return username || password || search || hash
      ? 'Enter only the folder, without a name, a password or a question mark.'
      : null;
  } catch {
    return 'Enter a whole address, for example https://updates.example.com/app.';
  }
}

export function UpdateSettingsForm(props: { settings: UpdateSettings; bridge: Updates }) {
  const { settings, bridge } = props;
  const managed = useManaged();
  const [setMode, setAddress, setDelay] = [
    managed('UpdateMode'),
    managed('UpdateAddress'),
    managed('UpdateDelayDays'),
  ];
  const form = useForm({
    initial: {
      mode: settings.mode,
      address: settings.address,
      delayDays: String(settings.delayDays),
      stayOn: settings.stayOn,
    },
    validate: ({ mode, address, delayDays, stayOn }) => {
      const days = parseNumber(delayDays);
      return {
        address:
          wrongAddress(address.trim()) ??
          (mode === 'automatic' && !address.trim() && !setAddress
            ? 'Enter where the new versions are, or choose another way.'
            : null),
        delayDays:
          days !== null && Number.isInteger(days) && days >= 0 && days <= 365
            ? null
            : 'Enter a whole number from 0 to 365.',
        stayOn: /^(\d{1,6}\.\d{1,6}\.\d{1,6})?$/.test(stayOn.trim())
          ? null
          : 'Enter a version such as 1.4.2, or leave this empty.',
      };
    },
    onSubmit: async ({ mode, address, delayDays, stayOn }) => {
      const place = address.trim().replace(/\/+$/, '');
      // Who enters an address and saves it wants the app to go there.
      if (mode !== 'off' && place !== '' && place !== settings.address) {
        await allowUpdates(place, false);
      }
      await bridge.change({
        mode,
        address: place,
        delayDays: parseNumber(delayDays) ?? 0,
        stayOn: stayOn.trim(),
      });
      if (mode !== 'off' && place !== '') void bridge.look();
    },
  });
  return (
    <Form form={form} submitLabel="Save the update settings">
      {setMode ? (
        <Locked setting={setMode} />
      ) : (
        <RadioField<UpdateMode>
          label="When there is a new version"
          options={[
            {
              value: 'automatic',
              label: 'Install it by itself',
              hint: 'The app loads it in the background and installs it when you quit.',
            },
            {
              value: 'ask',
              label: 'Tell me, and wait',
              hint: 'The app asks once a day whether there is one, and does nothing more.',
            },
            {
              value: 'off',
              label: 'Do not ask',
              hint: 'The app never contacts the update address. You can still update from a file.',
            },
          ]}
          {...form.field('mode')}
        />
      )}
      {form.values.mode !== 'off' && (
        <>
          {setAddress ? (
            <Locked setting={setAddress} />
          ) : (
            <TextField
              label="Update address"
              optional={form.values.mode === 'ask'}
              type="url"
              dir="ltr"
              hint="The folder that holds “release.json”, over HTTPS. Your company can keep it on its own server. Saving allows the app to connect there."
              {...form.field('address')}
            />
          )}
          {setDelay ? (
            <Locked setting={setDelay} />
          ) : (
            <NumberField
              label="Wait before a new version is installed"
              unit="days"
              hint="A mistake in a new version is usually found in its first days."
              {...form.field('delayDays')}
            />
          )}
          <TextField
            label="Stay at this version at most"
            optional
            dir="ltr"
            hint="For example 1.4.2. The app takes no version after it."
            {...form.field('stayOn')}
          />
        </>
      )}
    </Form>
  );
}
