/** DAT-7: a hundred pairs are reviewed on this computer, without the mouse. */
import { expect, test, unwrap } from '../support/app';

const PAIRS = 100;

test('one hundred pairs are reviewed with the keyboard alone', async ({
  screens,
  goTo,
  engine,
  evidence,
}) => {
  test.setTimeout(180_000);
  const project = await unwrap(
    engine.POST('/api/v1/projects', {
      body: { name: 'SAMPLE claims', business_unit: 'SAMPLE unit', owner_name: 'SAMPLE owner' },
    }),
  );
  const draft = await unwrap(
    engine.POST('/api/v1/datasets/versions', {
      body: { project_id: project.id, name: 'SAMPLE questions' },
    }),
  );
  const path = { version_id: draft.id };
  for (let n = 1; n <= PAIRS; n++) {
    await unwrap(
      engine.POST('/api/v1/datasets/versions/{version_id}/rows', {
        params: { path },
        body: {
          messages: [
            { role: 'user', content: `SAMPLE question ${n}?`, learn: true },
            { role: 'assistant', content: `Made-up answer ${n}.`, learn: true },
          ],
          split: 'train',
          category: n % 2 ? 'SAMPLE hail' : 'SAMPLE travel',
        },
      }),
    );
  }

  const { keyboard } = screens;
  const row = screens.getByRole('region', { name: 'Row to review' });
  const at = async (place: number, done: number) => {
    await expect(screens.getByText(`Row ${place} of ${PAIRS}`)).toBeVisible();
    await expect(screens.getByText(new RegExp(`^${done} decisions?$`))).toBeVisible();
    // The keys work as soon as the row is there.
    await expect(row).toBeFocused();
  };
  const start = async (name: string) => {
    const button = screens.getByRole('button', { name });
    await expect(button).toBeVisible();
    await expect(async () => {
      await keyboard.press('Tab');
      await expect(button).toBeFocused({ timeout: 50 });
    }).toPass({ timeout: 20_000, intervals: [0] });
    await keyboard.press('Enter');
  };

  await goTo(`/datasets/versions/${draft.id}?part=review&project=${project.id}`);
  await start('Start the review');
  for (let place = 1; place <= PAIRS; place++) {
    await at(place, place - 1);
    if (place === 41) {
      // The user stops here, and goes on at the same place.
      await goTo('/datasets');
      await expect(screens.getByRole('heading', { name: 'Datasets', level: 1 })).toBeVisible();
      await goTo(`/datasets/versions/${draft.id}?part=review`);
      await start('Go on with the review');
      await at(place, place - 1);
    }
    if (place % 10 === 0) {
      await keyboard.press('r');
      await expect(screens.getByRole('form', { name: 'Reject the row' })).toBeVisible();
      await keyboard.press('1');
      await keyboard.press('Enter');
    } else if (place % 10 === 5) {
      await keyboard.press('e');
      await expect(screens.getByLabel('Answer', { exact: true })).toBeFocused();
      // To the end of the text. A Mac has another key for that.
      await keyboard.press(process.platform === 'darwin' ? 'Meta+ArrowDown' : 'Control+End');
      await keyboard.type(' With one more sentence.');
      await keyboard.press('Tab');
      await keyboard.press('4');
      await keyboard.press('Enter');
    } else {
      await keyboard.press('a');
    }
  }
  await expect(screens.getByText('Every row has a decision')).toBeVisible();

  const review = await unwrap(
    engine.GET('/api/v1/datasets/versions/{version_id}/review', { params: { path } }),
  );
  expect(review.decisions).toEqual({ accept: 80, edit: 10, reject: 10 });
  expect(review.whole).toMatchObject({ reviewed: PAIRS, accepted: 80, share: 0.8 });
  const edited = review.sample?.items.find((item) => item.state === 'edited');
  const details = await unwrap(
    engine.GET('/api/v1/datasets/versions/{version_id}/rows/{row_id}', {
      params: { path: { ...path, row_id: edited?.row_id ?? '' } },
    }),
  );
  expect(details.row.messages[1]?.content).toMatch(/With one more sentence\.$/);
  expect(details.original?.messages[1]?.content).toMatch(/^Made-up answer \d+\.$/);
  expect(details.review).toMatchObject({ decision: 'edit', rubric_version: 1 });
  expect(details.review?.decided_by).toBeTruthy();
  evidence.note(`${PAIRS} pairs: 80 accepted, 10 edited, 10 rejected, no click`);
});
