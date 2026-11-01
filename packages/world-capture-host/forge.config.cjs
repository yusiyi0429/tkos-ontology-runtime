const profiles = { development: './forge-base.cjs', internal: './trial.config.cjs', release: './release.config.cjs' };
const profile = process.env.WORLD_CAPTURE_BUILD ?? 'development';
if (!Object.hasOwn(profiles, profile)) throw new Error('WORLD_CAPTURE_BUILD must be development, internal or release.');
module.exports = require(profiles[profile]);
