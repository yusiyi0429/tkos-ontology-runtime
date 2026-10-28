const path = require('node:path');

module.exports = {
  outDir: path.resolve(__dirname, '../../artifacts/world-capture-host'),
  packagerConfig: {
    asar: true,
    name: 'World Capture',
    executableName: 'WorldCapture',
    appBundleId: 'com.example.world.capture',
    appCategoryType: 'public.app-category.productivity',
    // Signing and update feeds require a separately approved release configuration.
    ignore: [/^\/tests(?:\/|$)/, /^\/README\.md$/, /^\/node_modules\/@tkos\/world-capture\/tests(?:\/|$)/],
  },
  makers: [
    { name: '@electron-forge/maker-zip', platforms: ['darwin', 'win32'] },
    { name: '@electron-forge/maker-dmg', platforms: ['darwin'], config: { format: 'ULFO' } },
    { name: '@electron-forge/maker-squirrel', platforms: ['win32'], config: {
      name: 'WorldCapture', setupExe: 'WorldCaptureSetup.exe', noMsi: true,
    } },
  ],
};
