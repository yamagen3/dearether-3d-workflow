// 朝露の草と散らばる石。配置は固定シード、揺れは頂点シェーダーで uTime だけに依存。
import { BufferAttribute, BufferGeometry, Color, DoubleSide, Group, IcosahedronGeometry, InstancedMesh, Matrix4, MeshStandardMaterial, Quaternion, Vector3 } from 'three';
import { mergeVertices } from 'three/addons/utils/BufferGeometryUtils.js';
import { applyAtmosphere } from '../glsl/atmosphere.js';
import { fbm, rng } from '../core/random.js';

const smooth = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
const UP = new Vector3(0, 1, 0);

/** 1株 = 細い葉の束。aBlade = (中心線 x, 中心線 z, 根元0→先端1) */
function tuftGeometry(blades, seed) {
  const r = rng(seed), pos = [], blade = [], tone = [], idx = [], rows = [0, 0.4, 0.74, 1];
  for (let b = 0; b < blades; b++) {
    const a = r() * 6.283, ox = Math.cos(a) * r() * 0.11, oz = Math.sin(a) * r() * 0.11, lean = 0.12 + r() * 0.42, dir = a + (r() - 0.5) * 1.6, H = 0.55 + r() * 0.45, w = 0.006 + r() * 0.0055, face = r() * 6.283, base = pos.length / 3, t0 = r();
    rows.forEach((v, i) => {
      const cx = ox + Math.cos(dir) * lean * v * v, cz = oz + Math.sin(dir) * lean * v * v, y = H * (v - 0.16 * lean * v * v), half = w * (1 - v * 0.82);
      for (const s of i === 3 ? [0] : [-1, 1]) { pos.push(cx + Math.cos(face) * half * s, y, cz + Math.sin(face) * half * s); blade.push(cx, cz, v); tone.push(t0); }
    });
    idx.push(base, base + 1, base + 2, base + 2, base + 1, base + 3, base + 2, base + 3, base + 4, base + 4, base + 3, base + 5, base + 4, base + 5, base + 6);
  }
  const g = new BufferGeometry(), nor = new Float32Array(pos.length); for (let i = 1; i < nor.length; i += 3) nor[i] = 1;
  g.setAttribute('position', new BufferAttribute(new Float32Array(pos), 3)); g.setAttribute('normal', new BufferAttribute(nor, 3));
  g.setAttribute('aBlade', new BufferAttribute(new Float32Array(blade), 3)); g.setAttribute('aTone', new BufferAttribute(new Float32Array(tone), 1)); g.setIndex(idx);
  return g;
}

/** 位置リストを区画ごとの InstancedMesh へ分け、視錐台カリングを効かせる */
function chunked(items, geometries, material, cell) {
  const cells = new Map(), group = new Group();
  items.forEach((it, i) => { const k = `${Math.floor(it.x / cell)},${Math.floor(it.z / cell)},${i % geometries.length}`; if (!cells.has(k)) cells.set(k, []); cells.get(k).push(it); });
  for (const [k, list] of cells) {
    const m = new InstancedMesh(geometries[+k.split(',')[2]], material, list.length);
    list.forEach((it, i) => { m.setMatrixAt(i, it.matrix); m.setColorAt(i, it.color); });
    m.computeBoundingSphere(); m.boundingSphere.radius += 0.6; group.add(m);
  }
  return group;
}

export function createGrass(scene, field, route, bake, bakeSize, uniforms, density) {
  const r = rng(5150), items = [], q = new Quaternion(), yaw = new Quaternion(), n = new Vector3();
  const bakeAt = (x, z) => { const c = Math.round((x / field.size + 0.5) * (bakeSize - 1)), w = Math.round((z / field.size + 0.5) * (bakeSize - 1)); return bake[(w * bakeSize + c) * 4] / 255; };
  const c0 = new Color('#43544a'), c1 = new Color('#7f8a6e'), c2 = new Color('#aa9e80');
  const tries = Math.round(560000 * density);
  for (let i = 0; i < tries; i++) {
    const x = -52 + r() * 84, z = -42 + r() * 84, pick = r(), size = r(), rot = r(), tint = r();
    if (field.surfaceId(x, z) !== 2) continue;
    const [d, t] = route.nearest(x, z);
    if (d > 34 || (t >= 68 && d < 1.12)) continue; // 木道の上には生やさない
    const nn = field.normal(x, z, 0.4);
    if (nn[1] < 0.8) continue;
    const patch = fbm(x * 0.22, z * 0.22, 41, 3), path = smooth(0.25, 1.5, d);
    const keep = (0.16 + 0.84 * smooth(0.32, 0.56, patch)) * (1.0 / (1 + (d / 7) ** 1.7)) * (0.1 + 0.9 * path);
    if (pick > keep) continue;
    const far = 1 + 0.55 * smooth(6, 24, d), h = (0.16 + 0.26 * size * size + 0.12 * patch) * (0.3 + 0.7 * path) * far, spread = h * (0.95 + 0.5 * tint) * (0.9 + 0.4 * far);
    n.fromArray(nn).lerp(UP, 0.5).normalize(); q.setFromUnitVectors(UP, n).multiply(yaw.setFromAxisAngle(UP, rot * 6.283));
    const dry = smooth(0.5, 0.75, fbm(x * 0.09, z * 0.09, 43, 3) + (tint - 0.5) * 0.25);
    items.push({
      x, z, matrix: new Matrix4().compose(new Vector3(x, field.height(x, z) - 0.02, z), q, new Vector3(spread * 1.5, h * 1.35, spread * 1.5)),
      color: c0.clone().lerp(c1, 0.25 + 0.75 * tint).lerp(c2, dry * 0.55).multiplyScalar(0.45 + 0.55 * bakeAt(x, z)),
    });
  }
  const a = scene.wind.direction_deg * Math.PI / 180;
  const material = applyAtmosphere(new MeshStandardMaterial({ roughness: 0.62, side: DoubleSide }), uniforms, {
    key: 'grass',
    uniforms: { uWind: { value: [Math.sin(a), -Math.cos(a), scene.wind.speed_mps, scene.wind.gust_amount] } },
    vertexPars: 'attribute vec3 aBlade; attribute float aTone; uniform float uTime; uniform sampler2D uNoise; uniform vec4 uWind; varying vec3 vBlade;',
    vertex: /* glsl */`
      vec3 root = (modelMatrix * instanceMatrix * vec4(0.0, 0.0, 0.0, 1.0)).xyz;
      float dcDist = distance(root, cameraPosition);
      // 遠い葉は画素幅まで太らせ、サブピクセルのチラつきを防ぐ
      float sx = length(instanceMatrix[0].xyz);
      transformed.xz = aBlade.xy + (transformed.xz - aBlade.xy) * max(1.0, dcDist * 0.13) / max(sx, 0.2) * 0.5;
      // 風: 面を渡っていく緩いうねり＋葉ごとのわずかな震え
      vec2 wp = root.xz - uWind.xy * uTime * uWind.z * 0.42;
      float gust = texture2D(uNoise, wp * 0.021).r, sway = sin(uTime * 1.55 + aTone * 5.0 + dot(root.xz, vec2(0.9, 1.3)));
      float push = (0.10 + 0.30 * (gust - 0.35) * (1.0 + uWind.w) + 0.035 * sway) * aBlade.z * aBlade.z * instanceMatrix[1].y;
      vec3 dcBend = vec3(uWind.x, -0.28, uWind.y) * push;
      transformed += (vec4(dcBend, 0.0) * instanceMatrix).xyz / vec3(dot(instanceMatrix[0].xyz, instanceMatrix[0].xyz), dot(instanceMatrix[1].xyz, instanceMatrix[1].xyz), dot(instanceMatrix[2].xyz, instanceMatrix[2].xyz));
      vBlade = vec3(aBlade.z, aTone, gust);`,
    fragmentPars: 'varying vec3 vBlade;',
    fragment: {
      map_fragment: /* glsl */`@
        diffuseColor.rgb *= mix(0.34, 1.25, smoothstep(0.0, 0.9, vBlade.x)) * (0.78 + 0.44 * vBlade.y);
        diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.34, 0.39, 0.40), smoothstep(0.55, 1.0, vBlade.x) * (0.14 + 0.16 * vBlade.z)); // 先端の露の白み
        dcAO = mix(0.45, 1.0, vBlade.x);`,
      lights_fragment_end: '@\n reflectedLight.directSpecular *= 0.12; reflectedLight.indirectSpecular *= 0.35;',
      // 葉の表裏で明滅しないよう、地面寄りのなめらかな法線で陰影を付ける
      normal_fragment_maps: 'normal = normalize(vNormal);',
    },
  });
  const group = chunked(items, [tuftGeometry(6, 1), tuftGeometry(7, 2), tuftGeometry(6, 3)], material, 11);
  group.userData.count = items.length; group.userData.blades = Math.round(items.length * 19 / 3);
  return group;
}

export function createScatterRocks(field, route, textures, uniforms) {
  const r = rng(808), items = [], q = new Quaternion(), e = new Quaternion();
  const geos = [1, 2, 3, 4].map((s) => {
    const g = mergeVertices(new IcosahedronGeometry(1, 3).deleteAttribute('uv').deleteAttribute('normal')), p = g.attributes.position, v = new Vector3(), k = rng(s * 91), planes = Array.from({ length: 9 }, () => [new Vector3(k() - 0.5, k() - 0.5, k() - 0.5).normalize(), 0.6 + k() * 0.28]);
    for (let i = 0; i < p.count; i++) {
      v.fromBufferAttribute(p, i);
      for (const [n, w] of planes) { const d = v.dot(n) - w; if (d > 0) v.addScaledVector(n, -d * 0.92); }
      v.multiplyScalar(0.94 + 0.16 * fbm(v.x * 2 + v.z + 9, v.y * 2 - v.z + 9, s, 3)); p.setXYZ(i, v.x, v.y * 0.66, v.z);
    }
    g.computeVertexNormals(); return g;
  });
  for (let i = 0; i < 60000 && items.length < 2600; i++) {
    const x = -40 + r() * 62, z = -38 + r() * 88, pick = r(), s0 = r(), a = r(), b = r(), c = r(), id = field.surfaceId(x, z), [d, t] = route.nearest(x, z);
    if (id === 0 || id === 4 || d > 14 || d < (t > 68 ? 1.25 : 0.95)) continue;
    const bias = id === 3 ? 0.9 : id === 1 ? 0.4 * smooth(6, 1, d) : 0.010;
    if (pick > bias || field.normal(x, z, 0.4)[1] < 0.72) continue;
    const s = (id === 3 ? 0.018 + 0.07 * s0 ** 3 : 0.03 + 0.26 * s0 ** 4) * (d < 1.5 ? 0.55 : 1);
    q.setFromAxisAngle(UP, a * 6.283).multiply(e.setFromAxisAngle(new Vector3(1, 0, 0), (b - 0.5) * 0.5));
    items.push({ x, z, matrix: new Matrix4().compose(new Vector3(x, field.height(x, z) + s * (0.12 - 0.3 * b), z), q, new Vector3(s * (0.8 + c * 0.6), s, s)), color: new Color().setScalar(0.55 + 0.6 * c) });
  }
  const material = applyAtmosphere(new MeshStandardMaterial({ color: '#4e4f50', roughness: 0.7 }), uniforms, {
    key: 'scatter', uniforms: { tRock: { value: textures.rock } }, fragmentPars: 'uniform sampler2D tRock;',
    fragment: { map_fragment: '@\n  vec4 rk = texture2D(tRock, vWorldPos.xz * 1.1 + vWorldPos.y * 0.8); diffuseColor.rgb *= 0.35 + 1.2 * rk.a; dcAO = 0.75;',
      normal_fragment_maps: 'normal = normalize(normal - 0.8 * (viewMatrix * vec4(rk.r * 2.0 - 1.0, 0.0, rk.g * 2.0 - 1.0, 0.0)).xyz);' },
  });
  return chunked(items, geos, material, 16);
}
