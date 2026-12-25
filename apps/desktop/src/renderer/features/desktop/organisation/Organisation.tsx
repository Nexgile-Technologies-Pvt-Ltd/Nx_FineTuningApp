/** The settings that nobody can change in the app, because the organisation has set them. */
import { Card, KeyValueList, Notice, StatusLabel } from '@nexgile/ui';
import type { ManagedSetting } from '../../../../preload/contract';
import { labelOf, useOrganisation, textOf } from './managed';

/** In the place of a field. */
export function Locked({ setting }: { setting: ManagedSetting }) {
  return (
    <KeyValueList
      items={[
        {
          label: labelOf(setting),
          value: (
            <>
              <span dir="auto">{textOf(setting)}</span>{' '}
              <StatusLabel tone="quiet">Set by your organisation</StatusLabel>
            </>
          ),
        },
      ]}
    />
  );
}

/** On the settings screen, only on a computer that an organisation manages. */
export function OrganisationCard() {
  const settings = useOrganisation()?.settings ?? [];
  if (settings.length === 0) return null;
  const wrong = settings.filter(({ isValid }) => !isValid);
  return (
    <Card title="Set by your organisation">
      <div className="nx-stack">
        <p>
          Nobody can change these in the app. Everything else is up to you. What you had chosen
          yourself comes back when your organisation no longer sets it.
        </p>
        <KeyValueList
          items={settings.map((setting) => ({
            label: labelOf(setting),
            value: <span dir="auto">{textOf(setting)}</span>,
          }))}
        />
        {wrong.length > 0 && (
          <Notice tone="warn" title="Some of it does not work">
            The app cannot use the value for {wrong.map(({ name }) => name).join(', ')}, or a part
            of it, so it takes the careful choice. Tell the person who manages this app. The log of
            the app says what is wrong.
          </Notice>
        )}
      </div>
    </Card>
  );
}

/** Above every screen, until the app starts again. */
export function OrganisationNews() {
  const state = useOrganisation();
  if (state?.isReplaced) {
    return (
      <Notice tone="warn" title="A new version of this app was installed">
        You still use the old one, and parts of it are gone. Finish what you are doing, then quit
        the app and start it again.
      </Notice>
    );
  }
  if (!state?.isChanged) return null;
  return (
    <Notice tone="info" title="Your organisation has changed settings of this app">
      They count from the next start. Quit the app and start it again when it suits you. Until then
      everything works as before.
    </Notice>
  );
}
