/** One button that starts the next step. Nothing when its screen is not in this version. */
import { Button } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { useFirstOpenPath } from '../../../app/open-paths';
import { type Part, placeOf } from './words';

export function NextStep(props: {
  action: string;
  lineId: string;
  onOpenPart: (part: Part) => void;
}) {
  const { action, lineId, onOpenPart } = props;
  const navigate = useNavigate();
  const firstOpen = useFirstOpenPath();
  const place = placeOf(action, lineId);
  if (!place) return null;
  if ('part' in place) {
    return (
      <Button variant="primary" onClick={() => onOpenPart(place.part)}>
        {place.label}
      </Button>
    );
  }
  if (!firstOpen(place.route ?? place.path)) return null;
  return (
    <Button variant="primary" onClick={() => void navigate(place.path)}>
      {place.label}
    </Button>
  );
}
