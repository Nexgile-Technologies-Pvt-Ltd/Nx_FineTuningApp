import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { NoProject, projectOf, Trail } from '../project';
import { RunNotice } from '../RunNotice';
import { useRun } from '../requests';

/** The user decides how long the app keeps the originals. */
export function OriginalsScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  if (!projectId) return <NoProject />;
  return (
    <div className="nx-stack">
      <PageHeader title="Originals" trail={<Trail projectId={projectId} />}>
        The app keeps each original encrypted and apart from its redacted chunks, until you delete
        it.
      </PageHeader>
      <Originals projectId={projectId} />
    </div>
  );
}

function Originals({ projectId }: { projectId: string }) {
  const [asking, setAsking] = useState(false);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/privacy/originals', {
          params: { query: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  const reload = state.status === 'ready' ? state.reload : null;
  const refresh = useCallback(() => reload?.(), [reload]);
  const known = state.status === 'ready' ? state.data.run : null;
  const { run, active, problem, start, tell } = useRun(known, refresh);
  return (
    <Load state={state} loadingLabel="Counting the originals">
      {(found) => (
        <Card
          title="What is kept"
          actions={
            found.finished > 0 && (
              <Button variant="danger" icon="trash" busy={active} onClick={() => setAsking(true)}>
                Delete the originals that are not needed
              </Button>
            )
          }
        >
          <RunNotice
            run={run}
            problem={problem}
            label="Deleting originals"
            onTell={(what) => void tell(what)}
          />
          <KeyValueList
            items={[
              { label: 'Originals kept', value: formatNumber(found.kept) },
              { label: 'Not needed any more', value: formatNumber(found.finished) },
              { label: 'Deleted after redaction', value: formatNumber(found.deleted) },
            ]}
          />
          {found.kept > 0 && found.finished === 0 && (
            <Notice tone="info" title="Every original that is kept is still needed.">
              An original is needed until its chunks are cut. Copies that you removed keep theirs
              too, so that you can bring them back.
            </Notice>
          )}
          <ConfirmDialog
            open={asking}
            danger
            title={`Delete ${plural(found.finished, 'original', 'originals')} for good?`}
            confirmLabel="Delete them for good"
            typeToConfirm="delete"
            onConfirm={() =>
              start(() =>
                unwrap(
                  engine.POST('/api/v1/curation/privacy/originals/deletions', {
                    body: { project_id: projectId },
                  }),
                ),
              )
            }
            onClose={() => setAsking(false)}
          >
            <WhatIsLost />
          </ConfirmDialog>
        </Card>
      )}
    </Load>
  );
}

/** What nobody can do any more without the original. */
export function WhatIsLost() {
  return (
    <>
      <p>
        The app deletes its copy of the file, the text and the pictures of the pages. The chunks
        that were cut stay in use, and so do your datasets. The file at your source stays too.
      </p>
      <p>
        You can never cut these documents again. If you change the rules for personal data or the
        size of the chunks later, they give no chunks any more.
      </p>
    </>
  );
}
