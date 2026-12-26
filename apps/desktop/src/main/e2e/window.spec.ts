/// <reference lib="dom" />
import { spawn } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import path from 'node:path';
import type { Page } from '@playwright/test';

import { answerQuestions, expect, launchArguments, launchEnvironment, test } from './app';

test('opens the first screen with no Node and no Electron in it', async ({ launch }) => {
  const { app, page } = await launch();
  await expect(page.getByRole('heading', { name: 'Test screens' })).toBeVisible();
  await expect(page.locator('#engine')).toHaveText('ready');
  const reachable = await page.evaluate(() =>
    ['require', 'process', 'module', 'Buffer', 'global', 'electron', 'ipcRenderer', 'nx'].filter(
      (name) => name in window,
    ),
  );
  expect(reachable).toEqual(['nx']);
  const preferences = await app.evaluate(({ BrowserWindow }) => {
    const contents = BrowserWindow.getAllWindows()[0]!.webContents;
    return (contents as unknown as { getLastWebPreferences(): object }).getLastWebPreferences();
  });
  expect(preferences).toMatchObject({
    contextIsolation: true,
    sandbox: true,
    nodeIntegration: false,
    webSecurity: true,
    webviewTag: false,
  });
});

test('a script in a document is shown as text and does not run', async ({ launch }) => {
  const { page } = await launch();
  const text = '<img src=x onerror="window.hacked = 1"><script>window.hacked = 1</script>';
  const problems: string[] = [];
  page.on('console', (message) => problems.push(message.text()));

  // The right way, as text.
  await page.evaluate((value) => {
    document.querySelector('#document')!.textContent = value;
  }, text);
  await expect(page.locator('#document')).toHaveText(text);

  // A mistake in a screen that puts it in as HTML. The content security policy still holds.
  await page.evaluate((value) => {
    document.querySelector('#document')!.innerHTML = value;
    const script = document.createElement('script');
    script.textContent = 'window.hacked = 1';
    document.body.append(script);
    const link = document.createElement('a');
    link.href = 'javascript:window.hacked = 1';
    document.body.append(link);
    link.click();
  }, text);
  await expect.poll(() => problems.join()).toContain('Content Security Policy');
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => 'hacked' in window)).toBe(false);
});

/** `page.click` would wait for a page that never comes, because the app refuses to go there. */
const click = (page: Page, link: string): Promise<void> =>
  page.evaluate((selector) => document.querySelector<HTMLElement>(selector)?.click(), link);

test('outside links open in the browser only after a check and a question', async ({ launch }) => {
  const { app, page } = await launch();
  const seen = await answerQuestions(app, 0);
  await click(page, '#outside');
  await expect.poll(seen).toEqual(['asked: Open example.com outside the app?']);

  await answerQuestions(app, 1);
  await click(page, '#outside');
  await expect.poll(seen).toContain('opened: https://example.com/page?from=document');
  await click(page, '#new-window');
  await expect.poll(seen).toContain('opened: https://example.com/new');

  await answerQuestions(app, 1);
  await click(page, '#hostile');
  const result = await page.evaluate(() => window.nx.app.openLink('ms-msdt:/id PCWDiagnostic'));
  expect(result).toMatchObject({ opened: false, reason: 'not_allowed' });
  await page.evaluate(() => {
    window.open('https://example.org/window');
  });
  await expect
    .poll(seen)
    .toEqual(['asked: Open example.org outside the app?', 'opened: https://example.org/window']);

  // Through all of this the app stayed where it was, in one window.
  expect(page.url()).toBe('nx-app://app/');
  expect(app.windows()).toHaveLength(1);
});

test('a crashed screen comes back at the same place while the engine keeps running', async ({
  launch,
}) => {
  const { app, page, dataFolder } = await launch();
  await page.evaluate(() => history.pushState(null, '', '/projects/7?tab=runs'));
  const crash = (): Promise<void> =>
    app.evaluate(({ BrowserWindow }) =>
      BrowserWindow.getAllWindows()[0]!.webContents.forcefullyCrashRenderer(),
    );
  const address = (): Promise<string> =>
    app.evaluate(({ BrowserWindow }) => {
      const contents = BrowserWindow.getAllWindows()[0]!.webContents;
      return contents.isLoading() || contents.isCrashed() ? 'loading' : contents.getURL();
    });
  // The answer of a page that goes away at this moment never comes, so each try has a time of its own.
  const heading = (): Promise<unknown> =>
    app
      .evaluate(({ BrowserWindow }) =>
        Promise.race([
          BrowserWindow.getAllWindows()[0]!.webContents.executeJavaScript(
            '[document.querySelector("h1"), document.querySelector("#route")].map((e) => e?.textContent).join(" ")',
          ),
          new Promise((resolve) => setTimeout(resolve, 1000, 'no answer')),
        ]),
      )
      .catch(() => 'not loaded yet');
  for (let time = 0; time < 3; time += 1) {
    await crash();
    await expect.poll(address).toBe('nx-app://app/projects/7?tab=runs');
    await expect.poll(heading).toBe('Test screens /projects/7?tab=runs');
  }
  // The fourth time within a minute it is left closed, so that it cannot go on for ever.
  await crash();
  await expect.poll(address).toBe('nx-app://app/_shell/crashed.html');
  await expect.poll(heading).toContain('This screen keeps closing');
  expect(readFileSync(path.join(dataFolder, 'starts.txt'), 'utf8').trim().split('\n')).toHaveLength(
    1,
  );
});

test('remembers its size, and comes back to the main screen when its own is gone', async ({
  launch,
}) => {
  const first = await launch();
  const bounds = (app: typeof first.app): Promise<Electron.Rectangle> =>
    app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]!.getBounds());
  await first.app.evaluate(({ BrowserWindow }) =>
    BrowserWindow.getAllWindows()[0]!.setSize(1100, 700),
  );
  await expect.poll(() => bounds(first.app)).toMatchObject({ width: 1100, height: 700 });
  await first.app.close();

  const file = path.join(first.dataFolder, 'desktop', 'window.json');
  expect(JSON.parse(readFileSync(file, 'utf8'))).toMatchObject({
    bounds: { width: 1100, height: 700 },
  });
  writeFileSync(file, JSON.stringify({ bounds: { x: 9000, y: 9000, width: 1100, height: 700 } }));

  const second = await launch({ dataFolder: first.dataFolder });
  const area = await second.app.evaluate(({ screen }) => screen.getPrimaryDisplay().workArea);
  const inside = async (): Promise<boolean> => {
    const now = await bounds(second.app);
    return (
      now.x >= area.x &&
      now.y >= area.y &&
      now.x < area.x + area.width &&
      now.y < area.y + area.height
    );
  };
  expect(await inside()).toBe(true);

  // A screen is unplugged while the window is on it.
  await second.app.evaluate(({ BrowserWindow }) =>
    BrowserWindow.getAllWindows()[0]!.setPosition(9000, 9000),
  );
  if (!(await inside())) {
    await second.app.evaluate(({ screen }) => screen.emit('display-removed'));
    await expect.poll(inside).toBe(true);
  }
});

test('is sharp on a screen with a different scale', async ({ launch }) => {
  const { app, page } = await launch({ env: { ELECTRON_FORCE_DEVICE_SCALE_FACTOR: '1.5' } });
  const scale = await app.evaluate(({ screen }) => screen.getPrimaryDisplay().scaleFactor);
  expect(await page.evaluate(() => window.devicePixelRatio)).toBe(scale);
});

test('follows the theme, and keeps the choice', async ({ launch }) => {
  const first = await launch();
  const isDark = (page: typeof first.page): Promise<boolean> =>
    page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches);
  // Playwright sets a light theme of its own, which would hide the one of the app.
  await first.page.emulateMedia({ colorScheme: null });
  await first.page.evaluate(() => window.nx.app.setTheme('dark'));
  await expect.poll(() => isDark(first.page)).toBe(true);
  await first.page.evaluate(() => window.nx.app.setTheme('light'));
  await expect.poll(() => isDark(first.page)).toBe(false);
  await first.page.evaluate(() => window.nx.app.setTheme('dark'));
  await first.app.close();
  const second = await launch({ dataFolder: first.dataFolder });
  expect((await second.page.evaluate(() => window.nx.app.info())).theme).toBe('dark');
});

test('the settings entry of the menu opens the settings screen', async ({ launch }) => {
  const { app, page } = await launch();
  await app.evaluate(({ Menu }) => Menu.getApplicationMenu()!.getMenuItemById('settings')!.click());
  await expect(page.locator('#route')).toHaveText('/settings');
});

test('goes back to the screen before, and forward again', async ({ launch }) => {
  const { app, page } = await launch();
  const choose = (id: string) =>
    app.evaluate(({ Menu }, name) => Menu.getApplicationMenu()!.getMenuItemById(name)!.click(), id);
  const route = page.locator('#route');
  const first = (await route.textContent()) ?? '';
  for (const hash of ['#/one', '#/two?tab=cases']) {
    await page.evaluate((it) => (window.location.hash = it), hash);
    await expect(route).toContainText(hash);
  }
  await choose('back');
  await expect(route).toContainText('#/one');
  await choose('forward');
  await expect(route).toContainText('#/two?tab=cases');
  // Loading a screen again adds the same place once more. One step is still enough.
  await choose('reload');
  await expect(route).toContainText('#/two?tab=cases');
  await choose('back');
  await expect(route).toContainText('#/one');
  await choose('back');
  await expect(route).toHaveText(first);
  // Before the first screen stood the page that waits for the engine. Nobody returns to it.
  const mouse = await page.context().newCDPSession(page);
  const press = async (button: 'back' | 'forward') => {
    for (const type of ['mousePressed', 'mouseReleased'] as const) {
      await mouse.send('Input.dispatchMouseEvent', { type, x: 200, y: 200, button, clickCount: 1 });
    }
  };
  await press('back');
  await choose('back');
  await page.waitForTimeout(300);
  await expect(route).toHaveText(first);
  // Chromium itself takes the buttons at the side of a mouse.
  await press('forward');
  await expect(route).toContainText('#/one');
  await press('back');
  await expect(route).toHaveText(first);
});

test('a second start brings the first window to the front', async ({ launch }) => {
  const { app, dataFolder } = await launch();
  await app.evaluate(({ BrowserWindow }) => {
    const [window] = BrowserWindow.getAllWindows();
    window!.hide();
  });
  const electron = await app.evaluate(() => process.execPath);
  const second = spawn(electron, launchArguments(dataFolder), {
    env: launchEnvironment(),
    stdio: 'ignore',
  });
  const code = await new Promise((resolve) => second.once('exit', resolve));
  expect(code).toBe(0);
  const visible = (): Promise<boolean> =>
    app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]!.isVisible());
  await expect.poll(visible).toBe(true);
  expect(readFileSync(path.join(dataFolder, 'starts.txt'), 'utf8').trim().split('\n')).toHaveLength(
    1,
  );
});

test('a link in a message opens its screen', async ({ launch }) => {
  const { app, page, dataFolder } = await launch({
    link: 'nx-finetuningapp://open?path=%2Fone%3Fproject%3D1',
    waitForScreen: false,
  });
  const route = page.locator('#route');
  await expect(route).toHaveText('/#/one?project=1');
  const electron = await app.evaluate(() => process.execPath);
  const click = async (link: string): Promise<void> => {
    const second = spawn(electron, [...launchArguments(dataFolder), link], {
      env: launchEnvironment(),
      stdio: 'ignore',
    });
    expect(await new Promise((resolve) => second.once('exit', resolve))).toBe(0);
  };
  await click('nx-finetuningapp://open?path=%2Ftwo');
  await expect(route).toHaveText('/two');
  // Not a screen of this app, so the window only comes to the front.
  await click('nx-finetuningapp://open?path=%2F%2Fexample.com');
  await expect(route).toHaveText('/two');
});

test('works on a Linux desktop without a tray and without notifications', async ({ launch }) => {
  test.skip(process.platform !== 'linux', 'Windows and macOS always have both');
  const { page } = await launch({
    env: {
      DBUS_SESSION_BUS_ADDRESS: 'unix:path=/does/not/exist',
      XDG_RUNTIME_DIR: '/does/not/exist',
    },
  });
  const info = await page.evaluate(() => window.nx.app.info());
  expect(info.capabilities).toEqual({ notifications: false, tray: false });
  expect(await page.evaluate(() => window.nx.notifications.show({ title: 'Done', body: '' }))).toBe(
    false,
  );
  await expect(page.getByRole('heading', { name: 'Test screens' })).toBeVisible();
});

test('files go from the chooser to the engine without their path reaching the window', async ({
  launch,
}) => {
  const { app, page, dataFolder } = await launch();
  const file = path.join(dataFolder, 'Prüfbericht 1.txt');
  const target = path.join(dataFolder, 'result.bin');
  writeFileSync(file, 'made-up content');
  // Playwright cannot operate the choosers of the system, so the test answers for the user.
  await app.evaluate(
    ({ dialog }, answers) => {
      dialog.showOpenDialog = () => Promise.resolve({ canceled: false, filePaths: [answers.file] });
      dialog.showSaveDialog = () => Promise.resolve({ canceled: false, filePath: answers.target });
    },
    { file, target },
  );
  const result = await page.evaluate(async () => {
    const [chosen] = await window.nx.files.choose({ kind: 'file' });
    const response = await window.nx.api.upload({
      path: '/api/v1/fake/echo',
      files: [{ field: 'file', handle: chosen!.id }],
    });
    const made = await window.nx.files.fromDrop([new File(['x'], '/etc/passwd')]);
    const invented = await window.nx.api.upload({
      path: '/api/v1/fake/echo',
      files: [{ field: 'file', handle: '/etc/passwd' }],
    });
    const save = await window.nx.files.chooseSave({ suggestedName: 'result.bin' });
    const saved = await window.nx.api.download({ path: '/api/v1/fake/file', to: save!.id });
    return {
      chosen,
      body: new TextDecoder().decode(response.body),
      made,
      invented: invented.status,
      saved: saved.ok,
    };
  });
  expect(result.chosen).toMatchObject({ kind: 'file', name: 'Prüfbericht 1.txt', size: 15 });
  expect(JSON.stringify(result.chosen)).not.toContain(path.basename(dataFolder));
  expect(result.body).toContain('made-up content');
  expect(result.made).toEqual([]);
  expect(result.invented).toBe(400);
  expect(result.saved).toBe(true);
  expect(existsSync(target)).toBe(true);
});

test('a screen saves bytes that it made, and gives the engine the path of a folder', async ({
  launch,
}) => {
  const { app, page, dataFolder } = await launch();
  const target = path.join(dataFolder, 'Kurve ä.png');
  await app.evaluate(
    ({ dialog }, answers) => {
      dialog.showOpenDialog = () =>
        Promise.resolve({ canceled: false, filePaths: [answers.folder] });
      dialog.showSaveDialog = () => Promise.resolve({ canceled: false, filePath: answers.target });
    },
    { folder: dataFolder, target },
  );
  const result = await page.evaluate(async () => {
    const save = await window.nx.files.chooseSave({ suggestedName: 'x.png' });
    await window.nx.files.write!(save!.id, new Uint8Array([1, 2, 3]));
    const [folder] = await window.nx.files.choose({ kind: 'folder' });
    const refused = await window.nx.files.write!(folder!.id, new Uint8Array(1))
      .then(() => 'saved')
      .catch((error: Error) => error.message);
    const echo = await window.nx.api.request({
      method: 'POST',
      path: '/api/v1/fake/echo',
      json: { settings: { folder: { $handle: folder!.id } } },
    });
    return { refused, echo: new TextDecoder().decode(echo.body) };
  });
  expect([...readFileSync(target)]).toEqual([1, 2, 3]);
  expect(result.refused).toBe(
    'The app no longer knows where to save this. Choose the place again.',
  );
  const sent = (JSON.parse(result.echo) as { body: string }).body;
  expect(JSON.parse(sent)).toEqual({ settings: { folder: dataFolder } });
});

test('a message with the wrong content is refused', async ({ launch }) => {
  const { page } = await launch();
  const attempt = await page.evaluate(() =>
    window.nx.api
      .request({ path: 42 } as unknown as Parameters<typeof window.nx.api.request>[0])
      .then(() => 'answered')
      .catch(() => 'refused'),
  );
  expect(attempt).toBe('refused');
});

test('shows the screens of the development server, still under its own address', async ({
  launch,
}) => {
  const server = http.createServer((_request, response) => {
    response.setHeader('content-type', 'text/html');
    response.end('<h1>From Vite</h1><script>document.title = "inline script"</script>');
  });
  await new Promise<void>((resolve) => server.listen(0, 'localhost', resolve));
  const { port } = server.address() as AddressInfo;
  const { page } = await launch({ env: { ELECTRON_RENDERER_URL: `http://localhost:${port}` } });
  await expect(page.getByRole('heading', { name: 'From Vite' })).toBeVisible();
  expect(await page.title()).toBe('inline script');
  expect(page.url()).toBe('nx-app://app/');
  server.close();
});
