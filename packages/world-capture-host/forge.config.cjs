const fs = require('node:fs/promises');
const path = require('node:path');

module.exports = {
  outDir: path.resolve(__dirname, '../../artifacts/world-capture-host'),
  packagerConfig: {
    // Native OS-store bindings load from the unpacked directory, not from inside the archive.
    asar: { unpack: '**/*.node' },
    name: 'World Capture',
    executableName: 'WorldCapture',
    appBundleId: 'com.example.world.capture',
    appCategoryType: 'public.app-category.productivity',
    // Signing and update feeds require a separately approved release configuration.
    ignore: [/^\/tests(?:\/|$)/, /^\/(?:README|EXTRACTION)\.md$/, /^\/node_modules\/@tkos\/world-capture\/tests(?:\/|$)/],
  },
  hooks: {
    // Windows stores credentials through its own bridge; the keyring binary is only loaded on macOS. Packager hands
    // module directories to its pruner instead of `ignore`, so the unused package is removed after pruning.
    packageAfterPrune: async (_config, buildPath, _electronVersion, platform) => {
      if (platform !== 'win32') return;
      const scope = path.join(buildPath, 'node_modules/@napi-rs');
      for (const name of await fs.readdir(scope).catch(() => [])) {
        if (name.startsWith('keyring-win32-')) await fs.rm(path.join(scope, name), { recursive: true, force: true });
      }
    },
  },
  makers: [
    { name: '@electron-forge/maker-zip', platforms: ['darwin', 'win32'] },
    { name: '@electron-forge/maker-dmg', platforms: ['darwin'], config: { format: 'ULFO' } },
    { name: '@electron-forge/maker-squirrel', platforms: ['win32'], config: {
      name: 'WorldCapture', setupExe: 'WorldCaptureSetup.exe', noMsi: true,
    } },
  ],
};
