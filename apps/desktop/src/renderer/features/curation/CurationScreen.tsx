import { PageHeader, Tabs } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { CategoriesTab } from './categories/CategoriesTab';
import { ChunksTab } from './chunks/ChunksTab';
import { DuplicatesTab } from './copies/DuplicatesTab';
import { CoverageTab } from './lines/CoverageTab';
import { MapTab } from './map/MapTab';
import { PrivacyTab } from './privacy/PrivacyTab';
import { NoProject, pathTo, projectOf } from './project';
import { VersionsTab } from './versions/VersionsTab';

const TABS = [
  { id: 'privacy', label: 'Personal data' },
  { id: 'categories', label: 'Categories' },
  { id: 'duplicates', label: 'Duplicates' },
  { id: 'versions', label: 'Old versions' },
  { id: 'chunks', label: 'Chunks' },
  { id: 'map', label: 'Concept map' },
  { id: 'coverage', label: 'Map for models' },
] as const;

type TabId = (typeof TABS)[number]['id'];

export function CurationScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const navigate = useNavigate();
  if (!projectId) return <NoProject />;
  const wanted = props.query.get('tab');
  const active: TabId = TABS.find((tab) => tab.id === wanted)?.id ?? 'privacy';
  return (
    <div className="nx-stack">
      <PageHeader title="Curation">
        Documents become passages for training here. Personal data and secrets come out first.
      </PageHeader>
      <Tabs<TabId>
        label="Steps of curation"
        tabs={TABS}
        active={active}
        onChange={(id) => navigate(pathTo(`?tab=${id}`, projectId), { replace: true })}
      >
        {active === 'privacy' && <PrivacyTab projectId={projectId} />}
        {active === 'categories' && <CategoriesTab projectId={projectId} />}
        {active === 'duplicates' && <DuplicatesTab projectId={projectId} />}
        {active === 'versions' && <VersionsTab projectId={projectId} />}
        {active === 'chunks' && <ChunksTab projectId={projectId} />}
        {active === 'map' && <MapTab projectId={projectId} />}
        {active === 'coverage' && <CoverageTab projectId={projectId} />}
      </Tabs>
    </div>
  );
}
