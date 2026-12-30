// PNG 厳密デコーダ（グレースケール 8/16bit）。canvas を通さないので 16bit が落ちない。
import { unzlibSync } from 'fflate';

const SIGNATURE = [137, 80, 78, 71, 13, 10, 26, 10];

const CRC = Uint32Array.from({ length: 256 }, (_, n) => {
  for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1;
  return n >>> 0;
});
function crc32(bytes) {
  let c = 0xffffffff;
  for (const b of bytes) c = CRC[(c ^ b) & 255] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

/** @returns {{width:number,height:number,bitDepth:8|16,data:Uint8Array|Uint16Array}} 行優先・上から下 */
export function decodeGrayPNG(buffer) {
  const bytes = new Uint8Array(buffer), view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (SIGNATURE.some((b, i) => bytes[i] !== b)) throw new Error('PNG ではありません');
  const idat = [];
  let head, pos = 8;
  while (pos < bytes.length) {
    const size = view.getUint32(pos), tag = String.fromCharCode(...bytes.subarray(pos + 4, pos + 8));
    const body = bytes.subarray(pos + 8, pos + 8 + size);
    if (crc32(bytes.subarray(pos + 4, pos + 8 + size)) !== view.getUint32(pos + 8 + size)) throw new Error(`PNG の CRC 不一致 (${tag})`);
    if (tag === 'IHDR') head = { width: view.getUint32(pos + 8), height: view.getUint32(pos + 12), bitDepth: body[8], colorType: body[9], interlace: body[12] };
    else if (tag === 'IDAT') idat.push(body);
    else if (tag === 'IEND') break;
    pos += size + 12;
  }
  const { width, height, bitDepth, colorType, interlace } = head;
  if (colorType !== 0 || interlace !== 0 || (bitDepth !== 8 && bitDepth !== 16)) throw new Error(`未対応の PNG 形式: colorType=${colorType} bitDepth=${bitDepth} interlace=${interlace}`);

  const packed = new Uint8Array(idat.reduce((n, c) => n + c.length, 0));
  idat.reduce((o, c) => (packed.set(c, o), o + c.length), 0);
  const raw = unzlibSync(packed), bpp = bitDepth / 8, stride = width * bpp;
  if (raw.length !== (stride + 1) * height) throw new Error('PNG の画素データ長が不正です');

  const out = new Uint8Array(stride * height);
  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)], src = y * (stride + 1) + 1, dst = y * stride;
    for (let i = 0; i < stride; i++) {
      const a = i >= bpp ? out[dst + i - bpp] : 0, b = y ? out[dst + i - stride] : 0, c = i >= bpp && y ? out[dst + i - stride - bpp] : 0;
      let p = 0;
      if (filter === 1) p = a;
      else if (filter === 2) p = b;
      else if (filter === 3) p = (a + b) >> 1;
      else if (filter === 4) { const e = a + b - c, pa = Math.abs(e - a), pb = Math.abs(e - b), pc = Math.abs(e - c); p = pa <= pb && pa <= pc ? a : pb <= pc ? b : c; }
      else if (filter !== 0) throw new Error(`未知の PNG フィルタ ${filter}`);
      out[dst + i] = raw[src + i] + p;
    }
  }
  if (bitDepth === 8) return { width, height, bitDepth, data: out };
  const data = new Uint16Array(width * height);
  for (let i = 0; i < data.length; i++) data[i] = (out[i * 2] << 8) | out[i * 2 + 1]; // big-endian
  return { width, height, bitDepth, data };
}
