/** 整数 PCM（16/24/32bit）・32bit float の WAV を、ブラウザに頼らず Float32Array へ展開する */
export function decodeWav(buffer) {
  const v = new DataView(buffer), tag = (o) => String.fromCharCode(v.getUint8(o), v.getUint8(o + 1), v.getUint8(o + 2), v.getUint8(o + 3));
  if (buffer.byteLength < 12 || tag(0) !== 'RIFF' || tag(8) !== 'WAVE') throw new Error('WAV ではありません');
  let fmt = null, data = null;
  for (let o = 12; o + 8 <= buffer.byteLength && !(fmt && data);) {
    const id = tag(o), size = v.getUint32(o + 4, true), at = o + 8;
    if (id === 'fmt ') {
      const code = v.getUint16(at, true); // 0xfffe (EXTENSIBLE) の実際の形式は SubFormat の先頭2バイト
      fmt = { code: code === 0xfffe ? v.getUint16(at + 24, true) : code, channels: v.getUint16(at + 2, true), sampleRate: v.getUint32(at + 4, true), align: v.getUint16(at + 12, true), bits: v.getUint16(at + 14, true) };
    } else if (id === 'data') data = { at, size: Math.min(size, buffer.byteLength - at) };
    o = at + size + (size & 1);
  }
  if (!fmt || !data) throw new Error('WAV の fmt / data がありません');
  const { code, channels, sampleRate, align, bits } = fmt, read = {
    '1/16': (o) => v.getInt16(o, true) / 32768,
    '1/24': (o) => (v.getUint16(o, true) | v.getInt8(o + 2) << 16) / 8388608,
    '1/32': (o) => v.getInt32(o, true) / 2147483648,
    '3/32': (o) => v.getFloat32(o, true),
  }[`${code}/${bits}`];
  if (!read) throw new Error(`未対応の WAV 形式です（形式 ${code} / ${bits}bit）`);
  const length = Math.floor(data.size / align);
  const planes = Array.from({ length: channels }, (_, c) => {
    const out = new Float32Array(length);
    for (let i = 0, o = data.at + c * bits / 8; i < length; i++, o += align) out[i] = read(o);
    return out;
  });
  return { sampleRate, length, channels: planes };
}
