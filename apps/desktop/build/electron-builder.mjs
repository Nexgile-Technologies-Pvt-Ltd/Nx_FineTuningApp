/**
 * How the installers are made. `package.py` runs it, after it built the engine and the app.
 * https://www.electron.build/configuration
 *
 * Without NX_SIGN=1 the result is an unsigned test build, and says so in its file name and
 * on the screen.
 */
import { readFileSync } from 'node:fs';

import { finishFolder } from './after-pack.mjs';

const signed = process.env.NX_SIGN === '1';
const label = signed ? '' : '-unsigned-test';
/** A second installer for Windows, which `package.py` makes from the same files. */
const allUsers = process.env.NX_ALL_USERS === '1';

/** @param {string} name */
function required(name) {
  const value = process.env[name];
  if (!value) throw new Error(`A signed build needs the variable ${name}. See docs/decisions/E03.5.md.`);
  return value;
}

/**
 * Whose signature an update has to carry (docs/decisions/E20.5.md). A test build can take one
 * more key, `<ID>:<public part>`, so that the way of an update can be tried without the real ones.
 */
function updateKeys() {
  const file = new URL(
    '../../../engine/nx_engine/modules/security/supply/keys.json',
    import.meta.url,
  );
  /** @type {{ keys: { id: string, ed25519: string, role: string }[] }} */
  const { keys } = JSON.parse(readFileSync(file, 'utf8'));
  const trusted = keys.filter(({ role }) => role !== 'withdrawn');
  if (signed) {
    if (trusted.length === 0) {
      throw new Error('A signed build needs the keys for updates. See docs/decisions/E20.5.md.');
    }
    return Object.fromEntries(trusted.map(({ id, ed25519 }) => [id, ed25519]));
  }
  const [id, ed25519] = (process.env.NX_UPDATE_TEST_KEY ?? '').split(':');
  return Object.fromEntries([
    ...trusted.map((key) => [key.id, key.ed25519]),
    ...(id && ed25519 ? [[id, ed25519]] : []),
  ]);
}

/** @type {import('electron-builder').Configuration} */
export default {
  appId: 'com.nexgile.nxfinetuning',
  productName: 'Nx FineTuningApp',
  // Links in messages open the app (`src/main/app-links.ts`). For Windows, `installer.nsh` does it.
  protocols: { name: 'Nx FineTuningApp', schemes: ['nx-finetuningapp'] },
  copyright: `Copyright © ${new Date().getFullYear()} Nexgile Technologies`,
  artifactName: `Nx-FineTuningApp-\${version}${label}-\${os}-\${arch}.\${ext}`,
  directories: { buildResources: 'build' },
  extraMetadata: {
    // Also the folder in which Windows installs the app.
    name: 'nx-finetuningapp',
    homepage: 'https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp',
    description: 'Fine-tune models on your own data, on your own computer',
    testBuild: !signed,
    // Where a new version is looked for until somebody changes it. Empty: nowhere.
    updateAddress: process.env.NX_UPDATE_ADDRESS ?? '',
    updateKeys: updateKeys(),
    // Lets a Linux desktop show the window under the entry of the app.
    desktopName: 'nx-finetuningapp.desktop',
  },

  // The built app holds everything it imports, so no package is copied.
  files: ['out/**', 'package.json', '!node_modules/**'],
  extraResources: [
    // `check_update.py` packs engines that it has changed.
    {
      from: (!signed && process.env.NX_ENGINE_FOLDER) || 'dist/engine/${os}-${arch}',
      to: 'engine',
      filter: ['**/*'],
    },
  ],
  electronLanguages: ['en-US'],
  asar: true,
  npmRebuild: false,
  publish: null,
  forceCodeSigning: signed,
  afterPack: finishFolder,
  // The first AppImage tools that need no FUSE 2, which new systems lack. NSIS 1.2.1 cannot build
  // on Linux yet: "Plugin command System::Call conflicts with a plugin in another directory".
  toolsets: { appimage: '1.0.3', winCodeSign: '1.1.0' },

  win: {
    target: [{ target: 'nsis', arch: 'x64' }],
    icon: 'build/icons/icon.png',
    // The bundled Python and its libraries as well, because AppLocker and similar rules check each file.
    signExts: ['.exe', '.dll', '.pyd'],
    ...(signed
      ? {
          // https://learn.microsoft.com/azure/artifact-signing/ The account comes from AZURE_TENANT_ID,
          // AZURE_CLIENT_ID and AZURE_CLIENT_SECRET.
          azureSignOptions: {
            publisherName: required('NX_PUBLISHER'),
            endpoint: required('NX_AZURE_ENDPOINT'),
            codeSigningAccountName: required('NX_AZURE_ACCOUNT'),
            certificateProfileName: required('NX_AZURE_PROFILE'),
          },
        }
      : { signExecutable: false }),
  },
  nsis: {
    oneClick: true,
    // For a computer that an organisation manages. It needs the rights of an administrator.
    perMachine: allUsers,
    ...(allUsers
      ? { artifactName: `Nx-FineTuningApp-\${version}${label}-\${os}-\${arch}-all-users.\${ext}` }
      : {}),
    include: 'build/windows/installer.nsh',
    deleteAppDataOnUninstall: false,
    uninstallDisplayName: '${productName}',
    installerLanguages: ['en_US'],
  },

  mac: {
    target: [
      { target: 'dmg', arch: 'arm64' },
      { target: 'zip', arch: 'arm64' }, // What an update downloads.
      { target: 'pkg', arch: 'arm64' }, // For a Mac that an organisation manages.
    ],
    icon: 'build/icons/icon.png',
    category: 'public.app-category.developer-tools',
    minimumSystemVersion: '14.0',
    hardenedRuntime: signed,
    entitlements: 'build/macos/app.entitlements',
    entitlementsInherit: 'build/macos/app.entitlements',
    // "-" signs without a certificate. Apple Silicon does not run a program without a signature.
    ...(signed ? {} : { identity: '-' }),
    // `after-pack.mjs` signs the engine first, with a name that never changes.
    signIgnore: ['/Contents/Resources/engine/'],
    // Reads APPLE_API_KEY, APPLE_API_KEY_ID and APPLE_API_ISSUER.
    notarize: signed,
    extendInfo: { LSApplicationCategoryType: 'public.app-category.developer-tools' },
  },
  dmg: { sign: signed },
  // Its certificate is another one, "Developer ID Installer". See `organisation/README.md`.
  pkg: {
    installLocation: '/Applications',
    // Otherwise macOS would put the new version where a user has moved another copy.
    isRelocatable: false,
    allowAnywhere: false,
    allowCurrentUserHome: false,
    scripts: 'macos/pkg-scripts',
  },

  linux: {
    target: ['AppImage', 'deb', 'rpm'].map((target) => ({ target, arch: 'x64' })),
    executableName: 'nx-finetuningapp',
    icon: 'build/icons/icon.png',
    category: 'Development',
    synopsis: 'Fine-tune models on your own data',
    maintainer: 'Nexgile Technologies',
    vendor: 'Nexgile Technologies',
    syncDesktopName: true,
  },
  deb: {
    appArmorProfile: 'build/linux/apparmor-profile.tpl',
    afterRemove: 'build/linux/after-remove.tpl',
  },
  rpm: {
    appArmorProfile: 'build/linux/apparmor-profile.tpl',
    afterRemove: 'build/linux/after-remove.tpl',
    fpm: [
      // Without the links to build IDs, which clash with other apps made with Electron.
      '--rpm-rpmbuild-define=_build_id_links none',
      // Level 9 takes twice as long and saves little.
      '--rpm-compression-level=6',
      // Otherwise the empty folders stay behind when the package is removed.
      '--directories=/opt/Nx FineTuningApp',
    ],
  },
};
