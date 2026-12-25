/** Tests the shared set-up itself, with the `hello` module. Copy it to start a scenario. */
import { expect, test, unwrap } from '../support/app';

test('the screens and the API show the same workspace', async ({
  screens,
  goTo,
  engine,
  evidence,
}) => {
  await goTo('/hello');
  await expect(screens.getByRole('heading', { name: 'No greetings yet' })).toBeVisible();
  await screens.getByLabel('Name').fill('Zoë');
  await screens.keyboard.press('Enter');
  await expect(screens.getByRole('list', { name: 'Greetings' })).toContainText('Hello, Zoë.');
  const greetings = await unwrap(engine.GET('/api/v1/hello/greetings'));
  expect(greetings.items).toHaveLength(1);
  evidence.note(`${greetings.items.length} greeting was stored`);
});

test('a part that needs hardware says "not run"', async ({ evidence }) => {
  evidence.notRun('this is how a missing GPU looks in the result');
  expect(true, 'this line is never reached').toBe(false);
});
