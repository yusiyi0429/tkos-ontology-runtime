// Internal trial packaging uses manual replacement, never the native automatic updater.
const fs = require('node:fs/promises');
const path = require('node:path');
const base = require('./forge-base.cjs');

let origin;
try { origin = new URL(process.env.WORLD_CAPTURE_ORIGIN); }
catch { throw new Error('Set WORLD_CAPTURE_ORIGIN to the approved HTTPS world origin.'); }
if (origin.protocol !== 'https:' || origin.username || origin.password || origin.pathname !== '/' || origin.search || origin.hash) {
  throw new Error('WORLD_CAPTURE_ORIGIN must be an HTTPS origin without credentials, path, query or fragment.');
}

module.exports = {
  ...base,
  outDir: path.resolve(__dirname, '../../artifacts/world-capture-internal'),
  makers: base.makers.filter(maker => maker.name !== '@electron-forge/maker-squirrel'),
  hooks: { ...base.hooks,
    packageAfterCopy: async (_config, buildPath) => {
      await fs.writeFile(path.join(buildPath, 'app/release.json'), JSON.stringify({
        world_origin: origin.origin, update_feed: null, internal_trial: true,
      }) + '\n');
    },
  },
};
