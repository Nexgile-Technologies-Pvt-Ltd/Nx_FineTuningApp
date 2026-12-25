import { PageHeader, Tabs } from '@nexgile/ui';
import { useState } from 'react';
import type { ScreenProps } from '../../app/feature';
import { Packs } from './Packs';
import { ThisComputer } from './ThisComputer';

const TABS = [
  { id: 'computer', label: 'This computer' },
  { id: 'packs', label: 'Add-on packs' },
] as const;

type TabId = (typeof TABS)[number]['id'];

/** Other screens link to a tab with `/compute?tab=packs`. */
export function ComputeScreen({ query }: Pick<ScreenProps, 'query'>) {
  const wanted = TABS.find((tab) => tab.id === query.get('tab'))?.id;
  const [active, setActive] = useState<TabId>(wanted ?? 'computer');
  return (
    <>
      <PageHeader title="Compute">
        What this computer can run, and the software it needs for that.
      </PageHeader>
      <Tabs label="Compute" tabs={TABS} active={active} onChange={setActive}>
        {active === 'computer' ? <ThisComputer /> : <Packs />}
      </Tabs>
    </>
  );
}
