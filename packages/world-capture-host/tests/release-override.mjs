import { createPackageWithOptions, extractAll } from '@electron/asar';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';

export const resources = executable => process.platform === 'darwin'
  ? join(dirname(dirname(executable)), 'Resources') : join(dirname(executable), 'resources');

// Tests only: rewrite app/release.json inside a disposable copy or test installation of the packaged app. Shipped
// artifacts keep their own release.json; a packaged build ignores --world-origin.
export async function overrideRelease(executable, release) {
  const archive = join(resources(executable), 'app.asar');
  const temporary = await mkdtemp(join(tmpdir(), 'world-release-'));
  try {
    extractAll(archive, temporary);
    await writeFile(join(temporary, 'app/release.json'), JSON.stringify(release));
    await createPackageWithOptions(temporary, archive, { unpack: '**/*.node' });
  } finally { await rm(temporary, { recursive: true, force: true }); }
}
