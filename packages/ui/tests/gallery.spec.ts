import { expect, test } from '@playwright/test';

import { expectAccessible, expectNothingCutOff, focused } from './helpers';

test.describe('accessibility checks of every component', () => {
  for (const theme of ['light', 'dark'] as const) {
    for (const contrast of ['system', 'on'] as const) {
      test(`${theme} theme, more contrast: ${contrast}`, async ({ page }) => {
        await page.goto(`/?theme=${theme}&contrast=${contrast}`);
        await expect(page.getByRole('grid', { name: 'Loaded questions' })).toBeVisible();
        await expect(page.getByRole('grid', { name: 'Questions', exact: true })).toBeVisible();
        await expectAccessible(page);
      });
    }
  }

  for (const [button, name] of [
    ['Open a dialog with a form', 'New project'],
    ['Open a side panel', 'Rows behind this mark'],
    ['Ask for confirmation', 'Archive the model line “Sample”?'],
    ['Delete something', 'Delete the model line “Sample”?'],
  ] as const) {
    test(`open dialog: ${name}`, async ({ page }) => {
      await page.goto('/?only=dialogs');
      await page.getByRole('button', { name: button }).click();
      const dialog = page.locator('dialog[open]');
      await expect(dialog.getByRole('heading', { name, level: 2 })).toBeVisible();
      await expectAccessible(page);
    });
  }
});

test('every control is reached with Tab and shows a focus mark', async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto('/');
  await expect(page.getByRole('grid', { name: 'Questions', exact: true })).toBeVisible();
  await expect(page.getByRole('grid', { name: 'Loaded questions' })).toBeVisible();
  // Everything that can take the focus by itself, except radio buttons that are
  // not chosen: the arrow keys move between those.
  const expected = await page.evaluate(() => {
    const all = [
      ...document.querySelectorAll<HTMLElement>('a[href], button, input, select, textarea, [tabindex="0"]'),
    ].filter(
      (element) =>
        element.tabIndex >= 0 &&
        !element.closest('[hidden]') &&
        element.getClientRects().length > 0 &&
        !(element as HTMLInputElement).disabled &&
        !(element instanceof HTMLInputElement && element.type === 'radio' && !element.checked),
    );
    all.forEach((element, index) => element.setAttribute('data-expected', String(index)));
    return all.length;
  });
  const reached = new Set<string>();
  const unmarked: string[] = [];
  for (let step = 0; step < expected * 2 + 20; step += 1) {
    await page.keyboard.press('Tab');
    const now = await focused(page);
    if (!now) break;
    if (!now.outline) unmarked.push(now.name);
    const id = await page.evaluate(() => document.activeElement?.getAttribute('data-expected'));
    if (id) reached.add(id);
  }
  expect(unmarked).toEqual([]);
  const missed = await page.evaluate(
    (seen) =>
      [...document.querySelectorAll('[data-expected]')]
        .filter((element) => !seen.includes(element.getAttribute('data-expected') as string))
        .map((element) => element.outerHTML.slice(0, 120)),
    [...reached],
  );
  expect(missed).toEqual([]);
  expect(expected).toBeGreaterThan(60);
});

test('buttons, tabs, checkboxes and radio buttons work with the keyboard', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Create project' }).first().focus();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Space');
  await expect(page.getByText('Pressed 2 times')).toBeVisible();

  const blocked = page.getByRole('button', { name: 'Release' });
  await blocked.focus();
  await expect(blocked).toBeFocused();
  await expect(blocked).toHaveAccessibleDescription(/The gate needs 200/);

  await page.getByRole('tab', { name: 'Runs' }).focus();
  await page.keyboard.press('ArrowRight');
  await expect(page.getByRole('tab', { name: 'Versions' })).toBeFocused();
  await expect(page.getByRole('tabpanel')).toContainText('The versions of this line.');
  await page.keyboard.press('End');
  await expect(page.getByRole('tab', { name: 'Tests' })).toHaveAttribute('aria-selected', 'true');

  await page.getByRole('checkbox', { name: 'Include test traffic' }).focus();
  await page.keyboard.press('Space');
  await expect(page.getByRole('checkbox', { name: 'Include test traffic' })).not.toBeChecked();

  await page.getByRole('radio', { name: 'Week' }).focus();
  await page.keyboard.press('ArrowDown');
  await expect(page.getByRole('radio', { name: 'Month' })).toBeChecked();
});

test('no state is shown by colour alone', async ({ page }) => {
  await page.goto('/?only=status');
  const labels = page.locator('.nx-status');
  expect(await labels.count()).toBeGreaterThan(10);
  const seen = await labels.evaluateAll((elements) =>
    elements.map((element) => ({
      words: element.textContent?.trim() ?? '',
      shape: element.querySelector('svg path')?.getAttribute('d') ?? '',
    })),
  );
  for (const label of seen) {
    expect(label.words).not.toBe('');
    expect(label.shape).not.toBe('');
  }
  // The six job states come first. Each has its own word and its own shape.
  const jobs = seen.slice(0, 6);
  expect(new Set(jobs.map((job) => job.words)).size).toBe(6);
  expect(new Set(jobs.map((job) => job.shape)).size).toBe(6);
});

test.describe('table', () => {
  test('100,000 rows: draws and loads only what is visible', async ({ page }) => {
    await page.goto('/?only=tables');
    const grid = page.getByRole('grid', { name: 'Large sample table' });
    await expect(grid.getByText('Sample question 1:')).toBeVisible();
    await expect(grid).toHaveAttribute('aria-rowcount', '100001');
    const requests = page.getByTestId('requests');
    const before = Number(await requests.textContent());

    // A jump to the end loads the last page and nothing in between.
    await grid.getByRole('row').nth(1).focus();
    await page.keyboard.press('End');
    await expect(grid.getByText('Sample question 100000:')).toBeVisible();
    expect(Number(await requests.textContent()) - before).toBeLessThanOrEqual(2);
    expect(await grid.getByRole('row').count()).toBeLessThan(60);

    await page.keyboard.press('Enter');
    await expect(page.getByTestId('opened')).toContainText('Sample question 100000:');
    await page.keyboard.press('Home');
    await expect(grid.getByText('Sample question 1:')).toBeVisible();
    await page.keyboard.press('PageDown');
    await expect(page.locator(':focus')).toHaveAttribute('aria-rowindex', /^\d+$/);
  });

  test('100,000 rows: scrolling stays smooth', async ({ page }) => {
    await page.goto('/?only=tables');
    const grid = page.getByRole('grid', { name: 'Large sample table' });
    await expect(grid.getByText('Sample question 1:')).toBeVisible();
    const frames = await grid.evaluate(
      (element) =>
        new Promise<number[]>((resolve) => {
          const box = element.parentElement as HTMLElement;
          const times: number[] = [];
          let last = performance.now();
          const step = (now: number) => {
            times.push(now - last);
            last = now;
            box.scrollTop += 180;
            if (times.length < 180) requestAnimationFrame(step);
            else resolve(times.slice(1));
          };
          requestAnimationFrame(step);
        }),
    );
    const sorted = [...frames].sort((a, b) => a - b);
    const p95 = sorted[Math.floor(sorted.length * 0.95)] as number;
    test.info().annotations.push({ type: 'p95 frame in ms', description: p95.toFixed(1) });
    console.log(`scrolling 100,000 rows: p95 frame ${p95.toFixed(1)} ms`);
    expect(p95).toBeLessThan(50);
  });

  test('the selection and the focus stay on the same items when the list changes', async ({
    page,
  }) => {
    await page.goto('/?only=tables');
    const grid = page.getByRole('grid', { name: 'Sample table with selection' });
    const row = (n: number) => grid.getByRole('row', { name: new RegExp(`Sample question ${n}:`) });
    await row(2).focus();
    await page.keyboard.press('Space');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Space');
    await expect(page.getByText('2 rows selected')).toBeVisible();
    await expect(row(3)).toBeFocused();

    // Without moving the focus, a new row arrives at the top.
    await page
      .getByRole('button', { name: 'Add a row at the top' })
      .evaluate((button: HTMLButtonElement) => button.click());
    await expect(row(1041)).toBeVisible();
    await expect(row(2)).toHaveAttribute('aria-selected', 'true');
    await expect(row(3)).toHaveAttribute('aria-selected', 'true');
    await expect(row(1)).toHaveAttribute('aria-selected', 'false');
    await expect(row(3)).toBeFocused();

    for (let i = 0; i < 3; i += 1) {
      await page.getByRole('button', { name: 'Remove the first row' }).click();
    }
    await expect(page.getByText('2 rows selected, 1 of them not in this list now')).toBeVisible();
    await expect(row(3)).toHaveAttribute('aria-selected', 'true');
  });

  test('sorts in both directions and says which', async ({ page }) => {
    await page.goto('/?only=tables');
    const grid = page.getByRole('grid', { name: 'Sample table with selection' });
    const header = grid.getByRole('columnheader', { name: 'Tokens' });
    await header.getByRole('button').click();
    await expect(header).toHaveAttribute('aria-sort', 'ascending');
    const first = async () =>
      Number(
        (await grid.getByRole('row').nth(1).getByRole('gridcell').last().textContent())?.replace(
          ',',
          '',
        ),
      );
    const low = await first();
    await header.getByRole('button').click();
    await expect(header).toHaveAttribute('aria-sort', 'descending');
    expect(await first()).toBeGreaterThan(low);
  });
});

test.describe('layout', () => {
  for (const [name, width] of [
    ['1,024 pixels wide', 1024],
    ['1,280 pixels at 200% zoom', 640],
    ['1,024 pixels at 200% zoom', 512],
  ] as const) {
    for (const long of ['off', 'on'] as const) {
      test(`${name}, text three times as long: ${long}`, async ({ page }) => {
        await page.setViewportSize({ width, height: 800 });
        await page.goto(`/?long=${long}`);
        await expect(page.getByRole('grid', { name: 'Loaded questions' })).toBeVisible();
        await expectNothingCutOff(page);
      });
    }
  }

  test('a dialog fits a small window and its buttons stay in reach', async ({ page }) => {
    await page.setViewportSize({ width: 512, height: 400 });
    await page.goto('/?only=dialogs&long=on');
    await page.getByRole('button', { name: /Open a dialog with a form/ }).click();
    const button = page.locator('dialog').getByRole('button', { name: /Create project/ });
    await button.scrollIntoViewIfNeeded();
    await expect(button).toBeInViewport();
    await expectNothingCutOff(page);
  });
});

test.describe('requests', () => {
  test('one that takes 30 seconds says so, and can be stopped', async ({ page }) => {
    await page.clock.install();
    await page.goto('/?only=states');
    const box = page.getByTestId('request');
    await page.getByRole('radio', { name: 'Takes 30 seconds' }).click();
    await page.clock.runFor(1000);
    await expect(box.getByRole('status')).toContainText('Loading sample questions');
    await expect(box.getByText('This is taking longer than usual')).toHaveCount(0);
    await page.clock.runFor(10_000);
    await expect(box.getByText('This is taking longer than usual')).toBeVisible();
    await box.getByRole('button', { name: 'Stop waiting' }).click();
    await expect(box.getByText('You stopped waiting')).toBeVisible();
    await box.getByRole('button', { name: 'Load again' }).click();
    await page.clock.runFor(31_000);
    await expect(box.getByRole('grid')).toBeVisible();
  });

  test('one that fails says what happened and what to do', async ({ page }) => {
    await page.goto('/?only=states');
    const box = page.getByTestId('request');
    await page.getByRole('radio', { name: 'Fails' }).click();
    await expect(box.getByRole('alert')).toContainText('The folder “Claims 2026” cannot be found.');
    await expect(box.getByRole('alert')).toContainText('Check that the drive is connected');
    await expect(box.getByRole('button', { name: 'Try again' })).toBeVisible();
  });

  test('one that returns nothing has its own state', async ({ page }) => {
    await page.goto('/?only=states');
    await page.getByRole('radio', { name: 'Returns nothing' }).click();
    await expect(page.getByTestId('request').getByText('No questions yet')).toBeVisible();
  });
});

test.describe('dialogs', () => {
  test('Escape asks before unsaved changes are lost', async ({ page }) => {
    await page.goto('/?only=dialogs');
    const opener = page.getByRole('button', { name: 'Open a dialog with a form' });
    await opener.click();
    const dialog = page.getByRole('dialog', { name: 'New project' });
    await dialog.getByLabel('Project name').fill('Half a name');

    // Twice, because a browser closes a dialog on the second Escape by itself.
    await page.keyboard.press('Escape');
    const question = page.getByRole('alertdialog', { name: 'Discard your changes?' });
    await expect(question).toBeVisible();
    await expect(question.getByRole('button', { name: 'Keep editing' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(question).toHaveCount(0);
    await expect(dialog.getByLabel('Project name')).toHaveValue('Half a name');

    await page.keyboard.press('Escape');
    await question.getByRole('button', { name: 'Discard changes' }).press('Enter');
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    await expect(opener).toBeFocused();
  });

  test('without changes Escape closes at once and the focus goes back', async ({ page }) => {
    await page.goto('/?only=dialogs');
    const opener = page.getByRole('button', { name: 'Open a side panel' });
    await opener.press('Enter');
    await expect(page.getByRole('dialog', { name: 'Rows behind this mark' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    await expect(opener).toBeFocused();
  });

  test('deleting asks for the name', async ({ page }) => {
    await page.goto('/?only=dialogs');
    await page.getByRole('button', { name: 'Delete something' }).click();
    const dialog = page.getByRole('alertdialog');
    const remove = dialog.getByRole('button', { name: 'Delete for good' });
    await remove.press('Enter');
    await expect(dialog).toBeVisible();
    await expect(remove).toHaveAccessibleDescription('Type the name first.');
    await dialog.getByLabel('Type “Sample” to confirm').fill('Sample');
    await remove.click();
    await expect(page.getByText('Deleted “Sample”.')).toBeVisible();
  });
});

test.describe('forms', () => {
  test('the focus goes to the first wrong field, and a refusal goes to its field', async ({
    page,
  }) => {
    await page.goto('/?only=forms');
    const name = page.getByLabel('Project name');
    await page.getByRole('button', { name: 'Create project' }).click();
    await expect(name).toBeFocused();
    await expect(name).toHaveAccessibleDescription(/Enter a name/);
    await name.fill('Claims');
    await page.keyboard.press('Enter');
    await expect(name).toHaveAccessibleDescription(/Try “Claims 2”/);
    await expect(name).toHaveValue('Claims');
    await name.fill('fail');
    await page.keyboard.press('Enter');
    await expect(page.getByText('The disk is full, so the project was not saved.')).toBeVisible();
    await expect(name).toHaveValue('fail');
    await name.fill('Claims 2');
    await page.keyboard.press('Enter');
    await expect(page.getByText('Created “Claims 2”.')).toBeVisible();
  });
});

test('refused files are listed with the reason', async ({ page }) => {
  await page.goto('/?only=files');
  await page.getByTestId('file-input-Documents').setInputFiles([
    { name: 'policy.pdf', mimeType: 'application/pdf', buffer: Buffer.from('sample') },
    { name: 'run.exe', mimeType: 'application/octet-stream', buffer: Buffer.from('sample') },
  ]);
  await expect(page.getByText('Added: policy.pdf')).toBeVisible();
  await expect(page.getByRole('list', { name: 'Files that were refused' })).toContainText(
    'run.exe was not added. Only .pdf, .docx, .txt can be added.',
  );
});

test('markup in a text does nothing', async ({ page }) => {
  let asked = false;
  page.on('dialog', async (dialog) => {
    asked = true;
    await dialog.dismiss();
  });
  await page.goto('/?only=code');
  await expect(page.getByText('<script>alert("text stays text")</script>')).toBeVisible();
  expect(asked).toBe(false);
});

test.describe('the operating system asks for', () => {
  test('less motion', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto('/?only=buttons');
    const spinner = page.locator('.nx-spinner').first();
    expect(await spinner.evaluate((e) => parseFloat(getComputedStyle(e).animationDuration))).toBeLessThan(0.001);
  });

  test('more contrast', async ({ page }) => {
    await page.goto('/?only=fields');
    const border = () =>
      page
        .getByLabel('Name', { exact: true })
        .evaluate((element) => getComputedStyle(element).borderTopColor);
    const normal = await border();
    await page.emulateMedia({ contrast: 'more' });
    expect(await border()).not.toBe(normal);
    await expectAccessible(page);
  });

  test('its own colours', async ({ page }) => {
    await page.emulateMedia({ forcedColors: 'active' });
    await page.goto('/?only=status');
    const label = page.locator('.nx-status').first();
    expect(await label.evaluate((e) => getComputedStyle(e).borderTopStyle)).toBe('solid');
  });

  test('a dark theme', async ({ page }) => {
    const colour = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    await page.goto('/?only=status');
    const light = await colour();
    await page.emulateMedia({ colorScheme: 'dark' });
    expect(await colour()).not.toBe(light);
  });
});

test.describe('the list screen that others copy', () => {
  test('filters, opens a row and adds one', async ({ page }) => {
    await page.goto('/?only=list-screen');
    const grid = page.getByRole('grid', { name: 'Questions' });
    await expect(grid).toBeVisible();
    await page.getByLabel('State', { exact: true }).selectOption('rejected');
    await expect(page.getByText('1,250 rows')).toBeVisible();
    await page.getByLabel('Search questions').fill('question 77:');
    await expect(page.getByText('No question matches').or(grid.getByRole('row').nth(1))).toBeVisible();
    await page.getByLabel('Search questions').fill('nothing like this');
    await page.getByRole('button', { name: 'Clear the filters' }).click();
    await grid.getByRole('row').nth(1).focus();
    await page.keyboard.press('Enter');
    await expect(page.getByRole('dialog', { name: 'Question' })).toContainText('Sample question 1:');
    await page.keyboard.press('Escape');

    await page.getByRole('button', { name: 'Add question' }).click();
    await page.getByRole('textbox', { name: 'Question' }).fill('A new sample question?');
    await page.getByRole('dialog').getByRole('button', { name: 'Add question' }).click();
    await expect(grid.getByText('A new sample question?')).toBeVisible();
  });
});
