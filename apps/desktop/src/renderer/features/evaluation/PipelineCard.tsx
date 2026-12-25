/** The same question for a build server: a command whose exit code stops a pipeline (EVL-13). */
import { Card, CodeView } from '@nexgile/ui';
import { Link } from 'react-router';

export function PipelineCard({ versionId }: { versionId: string }) {
  return (
    <Card title="Ask this in a build pipeline">
      <p>
        This command starts the tests that are missing, waits for them, and ends with the exit code
        0 only when the version passed. Any other code stops the pipeline. It comes with the Python
        package, and needs a key and an address that the build server can reach.{' '}
        <Link to="/api">Get them under “API”</Link>
      </p>
      <CodeView label="Command for a pipeline" text={`nxft check ${versionId}`} />
    </Card>
  );
}
