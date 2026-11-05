// What Node's zstd decompression gets wrong, found by trying it: handed a file that was cut short it returns the part it
// could decode without any error, and handed several frames in one piece it stops after the first, also without an
// error. Walking the frame and block headers (RFC 8878, no decompression) gives each frame's byte range, so a file is
// read frame by frame, and shows whether the file ends exactly where a frame ends.
const FRAME = 0xfd2fb528;
const SKIPPABLE = 0x184d2a50;

// The [start, end) range of every zstd frame in the file; skippable frames are passed over.
export async function zstdFrames(handle, size) {
  const buffer = Buffer.alloc(8);
  const read = async (at, length) => {
    if (at + length > size) throw new Error('zst_incomplete');
    const { bytesRead } = await handle.read(buffer, 0, length, at);
    if (bytesRead !== length) throw new Error('zst_incomplete');
    return buffer;
  };
  const frames = [];
  let at = 0;
  while (at < size) {
    const start = at;
    const magic = (await read(at, 4)).readUInt32LE(0);
    if (((magic & 0xfffffff0) >>> 0) === SKIPPABLE) {
      at += 8 + (await read(at + 4, 4)).readUInt32LE(0);
    } else if (magic === FRAME) {
      const descriptor = (await read(at + 4, 1))[0];
      const single = (descriptor >> 5) & 1;
      at += 5 + (single ? 0 : 1) + [0, 1, 2, 4][descriptor & 3] + [single, 2, 4, 8][descriptor >> 6];
      for (let last = false; !last;) {
        const block = (await read(at, 3)).readUIntLE(0, 3);
        const type = (block >> 1) & 3;
        if (type === 3) throw new Error('zst_corrupt');
        last = (block & 1) === 1;
        at += 3 + (type === 1 ? 1 : block >>> 3);
      }
      if ((descriptor >> 2) & 1) at += 4;
      if (at <= size) frames.push([start, at]);
    } else throw new Error('zst_corrupt');
    if (at > size) throw new Error('zst_incomplete');
  }
  return frames;
}
