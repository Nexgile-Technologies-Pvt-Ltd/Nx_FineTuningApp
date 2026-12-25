/** The same question for a build server: a script whose exit code stops a pipeline (EVL-13). */
import { Button, Card, CodeView, ErrorState, type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import script from '../../../../../../tests/acceptance/pipeline/release_check.py?raw';
import { saveFile } from '../../app/save-file';

const NAME = 'release_check.py';

export function PipelineCard({ versionId }: { versionId: string }) {
  const [problem, setProblem] = useState<Problem | null>(null);

  async function save() {
    setProblem(null);
    try {
      await saveFile(NAME, new Blob([script], { type: 'text/x-python' }));
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <Card
      title="Ask this in a build pipeline"
      actions={
        <Button icon="download" onClick={() => void save()}>
          Save the script
        </Button>
      }
    >
      <p>
        The script starts the tests that are missing, waits for them, and ends with the exit code 0
        only when the version passed. Any other code stops the pipeline. It needs an address that
        the build server can reach, a key and the Python package.{' '}
        <Link to="/api">Get them under “API”</Link>
      </p>
      <CodeView label="Command for a pipeline" text={`python3 ${NAME} ${versionId}`} />
      {problem && <ErrorState problem={problem} compact />}
    </Card>
  );
}
