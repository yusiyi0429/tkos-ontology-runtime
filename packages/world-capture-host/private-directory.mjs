import { execFile } from 'node:child_process';
import { chmod, lstat, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { promisify } from 'node:util';

const execute = promisify(execFile);

export async function privateDirectory(directory) {
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const stat = await lstat(directory);
  if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('Use the component private state directory.');
  if (process.platform !== 'win32') { await chmod(directory, 0o700); return; }
  const system = join(process.env.SystemRoot, 'System32');
  const { stdout } = await execute(join(system, 'whoami.exe'), ['/user', '/fo', 'csv', '/nh'], { windowsHide: true });
  const sid = stdout.match(/"(S-1-\d+(?:-\d+)+)"/i)?.[1];
  if (!sid) throw new Error('The current Windows user could not be established.');
  await execute(join(system, 'icacls.exe'), [directory, '/inheritancelevel:r', '/grant:r',
    `*${sid}:(OI)(CI)F`, '*S-1-5-18:(OI)(CI)F'], { windowsHide: true });
}
