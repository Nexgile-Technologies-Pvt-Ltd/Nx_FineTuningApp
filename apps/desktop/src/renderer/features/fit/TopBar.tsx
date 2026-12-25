/** What every screen of the open project has to show about the fit check (FIT-12, FIT-14). */
import { AnswerChanged } from './AnswerChanged';
import { OverruledNow } from './OverruledNow';

export function TopBar() {
  return (
    <>
      <OverruledNow />
      <AnswerChanged />
    </>
  );
}
