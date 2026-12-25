/** Charts that belong to a model version can go into its evidence pack (VIS-15). */
import { unwrap } from '@nexgile/api-client';
import { type ChartAttachment, ChartServicesProvider } from '@nexgile/ui/charts';
import type { ReactNode } from 'react';
import { engine } from './engine';

/**
 * Around the charts of one model version. Their menu "Export" then offers "Attach to evidence pack".
 * Without a version the menu says why it cannot.
 */
export function ChartsOfVersion(props: {
  versionId: string | null | undefined;
  /** For a screen that lists the attached charts. */
  onAttached?: () => void;
  children: ReactNode;
}) {
  const { versionId, onAttached, children } = props;
  if (!versionId) return children;
  const attach = async (chart: ChartAttachment) => {
    await attachChart(versionId, chart);
    onAttached?.();
  };
  return <ChartServicesProvider services={{ attach }}>{children}</ChartServicesProvider>;
}

async function attachChart(versionId: string, chart: ChartAttachment): Promise<void> {
  await unwrap(
    engine.POST('/api/v1/registry/versions/{version_id}/charts', {
      params: { path: { version_id: versionId } },
      body: {
        chart_id: chart.chartId,
        title: chart.title,
        finding: chart.finding,
        png_base64: await base64(chart.png),
        table_csv: await chart.csv.text(),
      },
    }),
  );
}

async function base64(file: Blob): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text = '';
  // `fromCharCode` takes only so many arguments at once.
  for (let start = 0; start < bytes.length; start += 0x8000)
    text += String.fromCharCode(...bytes.subarray(start, start + 0x8000));
  return btoa(text);
}
