import { dirname, resolve, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const output = resolve(dirname(fileURLToPath(import.meta.url)), '../../../artifacts/world-capture-host');
const bundle = join(output, `World Capture-${process.platform}-${process.arch}`);
process.env.CAPTURE_TEST_APP = process.platform === 'darwin'
  ? join(bundle, 'World Capture.app/Contents/MacOS/WorldCapture') : join(bundle, 'WorldCapture.exe');
await import('./desktop.test.mjs');
