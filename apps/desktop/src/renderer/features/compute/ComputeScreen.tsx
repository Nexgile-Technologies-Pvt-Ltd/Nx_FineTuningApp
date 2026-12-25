import { PageHeader, Tabs } from '@nexgile/ui';
import { useState } from 'react';
import type { ScreenProps } from '../../app/feature';
import { Cluster } from './Cluster';
import { Estimates } from './Estimates';
import { GpuServers } from './GpuServers';
import { Packs } from './Packs';
import { ThisComputer } from './ThisComputer';

const TABS = [
  { id: 'computer', label: 'This computer' },
  { id: 'servers', label: 'GPU servers' },
  { id: 'cluster', label: 'Cluster' },
  { id: 'packs', label: 'Add-on packs' },
  { id: 'estimates', label: 'Estimates' },
] as const;

type TabId = (typeof TABS)[number]['id'];

/** Other screens link to a tab with `/compute?tab=packs`. */
export function ComputeScreen({ query }: Pick<ScreenProps, 'query'>) {
  const wanted = TABS.find((tab) => tab.id === query.get('tab'))?.id;
  const [active, setActive] = useState<TabId>(wanted ?? 'computer');
  return (
    <>
      <PageHeader title="Compute">
        What this computer, your GPU servers and a shared cluster can run, the software for that,
        and how good the estimates were.
      </PageHeader>
      <Tabs label="Compute" tabs={TABS} active={active} onChange={setActive}>
        {active === 'computer' && <ThisComputer />}
        {active === 'servers' && <GpuServers />}
        {active === 'cluster' && <Cluster />}
        {active === 'packs' && <Packs />}
        {active === 'estimates' && <Estimates />}
      </Tabs>
    </>
  );
}
