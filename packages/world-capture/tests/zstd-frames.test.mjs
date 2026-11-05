import assert from 'node:assert/strict';
import { mkdtemp, open, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import zlib from 'node:zlib';
import { zstdFrames } from '../zstd.mjs';

async function walk(t, bytes) {
  const directory = await mkdtemp(join(tmpdir(), 'world-capture-zstd-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const path = join(directory, 'file.zst');
  await writeFile(path, bytes);
  const handle = await open(path, 'r');
  try { return { frames: await zstdFrames(handle, bytes.length) }; }
  catch (error) { return { error: error.message }; }
  finally { await handle.close(); }
}

const rows = count => Buffer.from(Array.from({ length: count }, (_, n) => JSON.stringify({ n, pad: 'x'.repeat(200) })).join('\n') + '\n');
const checksum = { params: { [zlib.constants.ZSTD_c_checksumFlag]: 1 } };

test('each zstd frame is found with its exact byte range, with or without a checksum, skippable frames passed over', async t => {
  const skippable = Buffer.alloc(8 + 5);
  skippable.writeUInt32LE(0x184d2a53, 0);
  skippable.writeUInt32LE(5, 4);
  const [a, b, c] = [rows(30000), rows(10), rows(20)];
  const parts = [zlib.zstdCompressSync(a), zlib.zstdCompressSync(b, checksum), zlib.zstdCompressSync(c)];
  for (const [label, pieces, expected] of [
    ['one frame', [parts[0]], [a]],
    ['with checksum', [parts[1]], [b]],
    ['three frames', parts, [a, b, c]],
    ['skippable between', [parts[0], skippable, parts[2]], [a, c]],
    ['empty file', [], []],
  ]) {
    const bytes = Buffer.concat(pieces);
    const { frames, error } = await walk(t, bytes);
    assert.equal(error, undefined, label);
    assert.equal(frames.length, expected.length, label);
    frames.forEach(([start, end], n) => assert.ok(zlib.zstdDecompressSync(bytes.subarray(start, end)).equals(expected[n]), `${label}: frame ${n}`));
  }
});

test('a file cut anywhere short of its last byte is incomplete, however little is missing', async t => {
  for (const options of [undefined, checksum]) {
    const bytes = zlib.zstdCompressSync(rows(30000), options);
    for (const missing of [1, 2, 3, 4, 5, 6, 100, 5000, Math.floor(bytes.length / 2), bytes.length - 3, bytes.length - 4, bytes.length - 8]) {
      const { error } = await walk(t, bytes.subarray(0, bytes.length - missing));
      assert.match(error ?? 'whole', /^zst_(incomplete|corrupt)$/, `${options ? 'checksum' : 'plain'} missing ${missing}`);
    }
  }
  const two = Buffer.concat([zlib.zstdCompressSync(rows(100)), zlib.zstdCompressSync(rows(30000))]);
  assert.equal((await walk(t, two.subarray(0, two.length - 1))).error, 'zst_incomplete', 'a cut in the second frame is seen');
});

test('bytes that are not a zstd frame, or follow the last frame, are corrupt', async t => {
  assert.equal((await walk(t, Buffer.from('this is not a zstd stream'))).error, 'zst_corrupt');
  assert.equal((await walk(t, Buffer.concat([zlib.zstdCompressSync(rows(10)), Buffer.from('trailing bytes')]))).error, 'zst_corrupt');
  assert.equal((await walk(t, Buffer.from([0x28, 0xb5]))).error, 'zst_incomplete');
});
