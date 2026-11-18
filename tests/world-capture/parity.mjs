// 对照：跑一遍 capture、round、start 三组测试，每一次钩子和子命令都由 harness.mjs 的 parityCall 从同一个沙箱状态起，
// 先跑 0.1.7 的 capture.sh、再跑 Go 程序，逐字节比两边的退出码、输出和沙箱里留下的每个文件（规则见 parityCall 上面的说明）。
// 测试本身按 Go 的结果往下走，照常核对库的条目。用法：node tests/world-capture/parity.mjs。只在 Mac 上跑：旧 sh 版只在 Mac 上能跑。
// 设 PARITY_KEEP=1 保留每次比的记录。
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = fileURLToPath(new URL('.', import.meta.url));
const suites = ['capture', 'round', 'start'].map(name => join(here, `${name}.test.mjs`));
const root = mkdtempSync(join(tmpdir(), 'world-capture-parity-'));

const run = spawnSync(process.execPath, ['--test', '--test-reporter=dot', ...suites], { stdio: 'inherit',
  env: { ...process.env, TKOS_CAPTURE_PARITY: root } });
let failed = run.status !== 0;
if (failed) console.log(`tests failed (exit ${run.status})`);

let calls = 0;
let expected = 0;
const tests = new Set();
const show = v => JSON.stringify(v)?.slice(0, 800);
for (const name of readdirSync(root)) {
  for (const line of readFileSync(join(root, name), 'utf8').split('\n').filter(Boolean)) {
    const call = JSON.parse(line);
    calls++;
    tests.add(call.test);
    if (call.diffs.length === 0) continue;
    // 测试里写明了这次两边本来就不同（sh 版已知的近似）：列出来，不算失败。
    if (call.expected) { expected++; console.log(`EXPECTED ${call.test}: ${call.kind} ${call.args.join(' ')} — ${call.expected}`); continue; }
    failed = true;
    console.log(`DIFF ${call.test}: ${call.kind} ${call.args.join(' ')}`);
    for (const d of call.diffs) console.log(`  ${d.path}\n    sh=${show(d.sh)}\n    go=${show(d.go)}`);
  }
}
console.log(`${calls} calls compared across ${tests.size} tests: ${failed ? 'DIFFERENT' : 'identical'}${expected ? ` (${expected} expected differences)` : ''}`);
if (process.env.PARITY_KEEP === '1') console.log(`records kept in ${root}`);
else rmSync(root, { recursive: true, force: true });
process.exit(failed ? 1 : 0);
