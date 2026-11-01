// Publisher-only configuration; no credentials are copied into the application.
const fs = require('node:fs/promises');
const path = require('node:path');
const base = require('./forge.config.cjs');

function required(name) {
  const value = process.env[name];
  if (!value?.trim()) throw new Error(`Missing publisher configuration: ${name}`);
  return value;
}

function https(name) {
  const url = new URL(required(name));
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) {
    throw new Error(`Publisher configuration must use HTTPS without credentials, query or fragment: ${name}`);
  }
  return url.href;
}

const origin = new URL(https('WORLD_CAPTURE_ORIGIN'));
if (origin.pathname !== '/') throw new Error('WORLD_CAPTURE_ORIGIN must be an origin.');
const feed = https('WORLD_CAPTURE_UPDATE_FEED');
let signing;
if (process.platform === 'darwin') {
  signing = { osxSign: { identity: required('WORLD_MAC_SIGN_IDENTITY') },
    osxNotarize: { keychainProfile: required('WORLD_MAC_NOTARY_PROFILE') } };
} else if (process.platform === 'win32') {
  const certificate = required('WORLD_WINDOWS_CERT_SHA1');
  if (!/^[a-fA-F0-9]{40}$/.test(certificate)) throw new Error('WORLD_WINDOWS_CERT_SHA1 must identify one certificate in the OS store.');
  signing = { windowsSign: { signWithParams: ['/sha1', certificate, '/fd', 'sha256', '/tr',
    https('WORLD_WINDOWS_TIMESTAMP_URL'), '/td', 'sha256'] } };
} else throw new Error('Signed World Capture builds require macOS or Windows.');

module.exports = {
  ...base,
  packagerConfig: { ...base.packagerConfig, ...signing },
  makers: base.makers.map(maker => maker.name === '@electron-forge/maker-squirrel'
    ? { ...maker, config: { ...maker.config, windowsSign: signing.windowsSign } } : maker),
  hooks: { ...base.hooks,
    packageAfterCopy: async (_config, buildPath, _electronVersion, platform) => {
      if (platform !== process.platform) throw new Error('Sign on the target operating system.');
      await fs.writeFile(path.join(buildPath, 'app/release.json'), JSON.stringify({
        world_origin: origin.origin, update_feed: feed,
      }) + '\n');
    },
  },
};
