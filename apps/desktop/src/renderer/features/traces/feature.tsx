import { defineFeature } from '../../app/feature';
import { CaptureScreen } from './CaptureScreen';
import { DoubtsScreen } from './DoubtsScreen';
import { ImportScreen } from './ImportScreen';
import { ReviewScreen } from './ReviewScreen';
import { RewriteScreen } from './RewriteScreen';
import { SampleScreen } from './SampleScreen';
import { SamplesScreen } from './SamplesScreen';
import { ThemeScreen } from './ThemeScreen';
import { ThemesScreen } from './ThemesScreen';
import { TraceScreen } from './TraceScreen';
import { TracesScreen } from './TracesScreen';

export default defineFeature({
  module: 'traces',
  menu: [{ label: 'Agent traces', icon: 'jobs', path: '/traces', group: 'data', order: 16 }],
  routes: [
    { path: '/traces', title: 'Agent traces', screen: TracesScreen },
    { path: '/traces/capture', title: 'Capture', screen: CaptureScreen },
    { path: '/traces/import', title: 'Import traces', screen: ImportScreen },
    { path: '/traces/review', title: 'Review of answers', screen: ReviewScreen },
    { path: '/traces/rewrites/:rewriteId', title: 'Better answers', screen: RewriteScreen },
    { path: '/traces/samples', title: 'Samples of traces', screen: SamplesScreen },
    { path: '/traces/samples/:sampleId', title: 'Sample of traces', screen: SampleScreen },
    { path: '/traces/themes', title: 'What goes wrong', screen: ThemesScreen },
    { path: '/traces/themes/:themeId', title: 'Theme of failures', screen: ThemeScreen },
    { path: '/traces/doubts', title: 'Doubts about graders', screen: DoubtsScreen },
    { path: '/traces/items/:traceId', title: 'Trace', screen: TraceScreen },
  ],
});
