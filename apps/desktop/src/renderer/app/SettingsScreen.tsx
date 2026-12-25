import { Card, KeyValueList, PageHeader, RadioField } from '@nexgile/ui';
import type { Schemas } from '@nexgile/api-client';
import type { Feature } from './feature';
import { type Theme, useTheme } from './theme';

export function SettingsScreen(props: {
  status: Schemas['CoreStatus'];
  /** Those that are switched on. They can add to the end. */
  features: readonly Feature[];
}) {
  const { status, features } = props;
  const [theme, setTheme] = useTheme();
  return (
    <>
      <PageHeader title="Settings" />
      <Card title="Look">
        <RadioField<Theme>
          label="Theme"
          value={theme}
          onChange={setTheme}
          options={[
            { value: 'system', label: 'As the system' },
            { value: 'light', label: 'Light' },
            { value: 'dark', label: 'Dark' },
          ]}
        />
        <p className="nx-hint">
          Text size, less motion and more contrast follow the settings of your system.
        </p>
      </Card>
      <Card title="About">
        <KeyValueList items={[{ label: 'Version of the engine', value: status.version }]} />
      </Card>
      {features.map(({ module, about: Part }) => Part && <Part key={module} />)}
    </>
  );
}
