// 用某个旧提交检出的宿主连接模块问一次 whoami，只打印分类结果（不打印凭证）。
// 用法：node host_probe.mjs <检出目录> <world 地址>，凭证从标准输入读。
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const [directory, origin] = process.argv.slice(2);
const token = readFileSync(0, 'utf8').trim();
const { runtimeConnection } = await import(pathToFileURL(join(directory, 'packages/world-capture-host/connection.mjs')));
const connection = runtimeConnection({ origin, credential: async () => token });
try {
  await connection.identity();
  console.log(JSON.stringify({ ok: true }));
} catch (error) {
  console.log(JSON.stringify({ ok: false, message: error.message }));
}
