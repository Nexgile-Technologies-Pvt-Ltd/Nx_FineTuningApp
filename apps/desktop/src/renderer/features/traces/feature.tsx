import { defineFeature } from '../../app/feature';
import { CaptureScreen } from './CaptureScreen';
import { ImportScreen } from './ImportScreen';
import { TraceScreen } from './TraceScreen';
import { TracesScreen } from './TracesScreen';

export default defineFeature({
  module: 'traces',
  menu: [{ label: 'Agent traces', icon: 'jobs', path: '/traces', group: 'data', order: 16 }],
  routes: [
    { path: '/traces', title: 'Agent traces', screen: TracesScreen },
    { path: '/traces/capture', title: 'Capture', screen: CaptureScreen },
    { path: '/traces/import', title: 'Import traces', screen: ImportScreen },
    { path: '/traces/items/:traceId', title: 'Trace', screen: TraceScreen },
  ],
});
