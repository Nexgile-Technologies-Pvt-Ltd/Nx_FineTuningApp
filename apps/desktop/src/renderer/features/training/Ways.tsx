/** Both ways to a small model begin on the same screen (TRN-15). The other way belongs to
 * `distill`, and shows only when that module is switched on (#14, dev12). */
import { Icon } from '@nexgile/ui';
import { Link } from 'react-router';
import { useFirstOpenPath } from '../../app/open-paths';

export function Ways({ place }: { place: string }) {
  const teacher = useFirstOpenPath()('/distill/new');
  if (teacher === null) return null;
  return (
    <nav aria-label="What the model learns from">
      <ul className="tr-ways">
        <li>
          <Link className="tr-way" to={`/training/new?${place}`} aria-current="page">
            <strong>
              <Icon name="check" /> Tune on my answers
            </strong>
            <span className="nx-hint">You have a dataset with questions and good answers.</span>
          </Link>
        </li>
        <li>
          <Link className="tr-way" to={`${teacher}?${place}`}>
            <strong>Learn from a teacher</strong>
            <span className="nx-hint">
              You have questions only. A larger model writes the answers.
            </span>
          </Link>
        </li>
      </ul>
    </nav>
  );
}
