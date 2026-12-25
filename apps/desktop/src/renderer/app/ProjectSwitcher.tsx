import { Button, SelectField } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { type ProjectChoice, useOpenProject } from './projects';

/** The practice project keeps its mark when somebody gives it another name. */
function labelOf({ name, archived, sample }: ProjectChoice): string {
  const marks = [archived && 'archived', sample && !/practice/i.test(name) && 'practice'];
  const said = marks.filter(Boolean).join(', ');
  return said ? `${name} (${said})` : name;
}

/**
 * Opening another project is a normal step to another screen: the app asks about
 * unsaved changes, and "back" leads to the project before.
 */
export function ProjectSwitcher(props: { goTo: string }) {
  const { projectId, projects } = useOpenProject();
  const navigate = useNavigate();
  if (projects === null) return null;
  if (projects.status === 'loading') return <p className="app-project">Loading projects</p>;
  if (projects.status !== 'ready') {
    return (
      <div className="app-project">
        <Button size="small" icon="refresh" onClick={projects.reload}>
          Load the projects again
        </Button>
      </div>
    );
  }
  const shown = projects.data.filter((one) => !one.archived || one.id === projectId);
  if (shown.length === 0) return <p className="app-project">No project yet</p>;
  return (
    <div className="app-project">
      <SelectField
        label="Project"
        hideLabel
        value={projectId ?? ''}
        options={shown.map((one) => ({
          value: one.id,
          label: labelOf(one),
        }))}
        onChange={(id) => navigate(`${props.goTo}?project=${encodeURIComponent(id)}`)}
      />
    </div>
  );
}
