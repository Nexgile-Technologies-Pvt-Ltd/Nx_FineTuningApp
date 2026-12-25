import { PageHeader } from '@nexgile/ui';
import type { ScreenProps } from '../../app/feature';
import { PrivacyTab } from './privacy/PrivacyTab';
import { NoProject, projectOf } from './project';

export function CurationScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  if (!projectId) return <NoProject />;
  return (
    <div className="nx-stack">
      <PageHeader title="Curation">
        Documents become passages for training here. Personal data and secrets come out first.
      </PageHeader>
      <PrivacyTab projectId={projectId} />
    </div>
  );
}
