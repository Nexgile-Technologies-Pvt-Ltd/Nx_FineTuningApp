/** Where someone begins who has never tuned a model. */
import { Button, Card, Notice } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { useOpenProject } from '../../../app/projects';
import { useRights } from '../../../app/rights';
import { useAction, useOpenPractice } from './use-guide';

export function PractiseButton({ label = 'Practise on made-up data' }: { label?: string }) {
  const open = useOpenPractice();
  const { busy, problem, run } = useAction();
  return (
    <>
      <Button icon="play" busy={busy !== null} onClick={() => run('open', open)}>
        {label}
      </Button>
      {problem && <Notice tone="bad">{problem}</Notice>}
    </>
  );
}

/** On the home screen, until there is a project with real work. */
export function FirstSteps() {
  const { projects } = useOpenProject();
  const navigate = useNavigate();
  const mayAdd = useRights()('manage', null);
  if (!mayAdd) return null;
  if (projects?.status !== 'ready' || projects.data.some((one) => !one.sample)) return null;
  return (
    <Card title="New here?">
      <div className="nx-stack">
        <p>
          A guide goes with you from a task to a tested model. At each step it says what the app
          does and what you decide. Try it on made-up expense claims first, or begin with a task of
          your own.
        </p>
        <div className="projects-guide-actions">
          <PractiseButton />
          <Button onClick={() => void navigate('/projects')}>Begin with my own task</Button>
        </div>
      </div>
    </Card>
  );
}
