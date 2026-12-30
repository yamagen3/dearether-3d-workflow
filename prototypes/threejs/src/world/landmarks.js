import { Color, Group, InstancedBufferAttribute, InstancedMesh, Matrix4, Quaternion, Vector3 } from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { applyAtmosphere } from '../glsl/atmosphere.js';
import { rng } from '../core/random.js';
import { planBoardwalk } from './boardwalk.js';
import { orNull } from './pbr.js';

const RAD = Math.PI / 180, TAU = Math.PI * 2, UP = new Vector3(0, 1, 0);
/** yaw_deg は前方(-Z)を向ける方位（北0・東90・時計回り）→ three.js の Y 回転は符号が逆 */
const yawToRotation = (deg) => -deg * RAD;

/**
 * 材質名 → 払暁の画に馴染ませる調整。color = 仕上がりの平均色, sat = 素材の色むらを残す量, contrast = 模様の濃さ。
 * 素材の albedo は平均色で割って模様だけを使う。ここに無い材質はマニフェストの色のまま貼る。
 */
const GRADE = {
  weathered_wood: { color: '#6c6863', sat: 0.6, contrast: 1.0, normal: 1.0, rough: 1.25 },
  lighthouse_plaster: { color: '#d2d0c9', sat: 0.8, contrast: 2.6, normal: 1.4, rough: 0.76 },
  cairn_stone: { color: '#6b6c69', sat: 0.32, contrast: 1.0, normal: 1.0, rough: 0.9 },
};
const ASSET_MAPS = ['albedo', 'normal_gl', 'roughness', 'ao']; // 変位は細分割しないメッシュでは使わない

/** 灯りの明るさの揺らぎ。t だけの関数（決定論的） */
function flicker(anim, t, seed) {
  const w = TAU * t / anim.period_sec;
  return 1 - anim.depth * (0.5 + 0.28 * Math.sin(w + seed) + 0.14 * Math.sin(w * 2.31 + seed * 2.7) + 0.08 * Math.sin(w * 5.17 + seed * 4.1));
}

/** 木道: camera_path の経路に沿って等間隔に踏板を敷く（配置は boardwalk.js）。上面 = ground_y */
function layBoardwalk(gltf, spec, cam, prepare) {
  const { planks } = planBoardwalk(spec, cam), r = rng(7070), pick = rng(7071);

  const group = new Group(), m = new Matrix4(), q = new Quaternion(), e = new Quaternion(), X = new Vector3(1, 0, 0), Z = new Vector3(0, 0, 1);
  gltf.scene.updateMatrixWorld(true);
  gltf.scene.traverse((o) => {
    if (!o.isMesh) return;
    const mesh = new InstancedMesh(o.geometry, prepare(o.material), planks.length);
    planks.forEach(([x, y, z, az], i) => {
      const j = () => r() * 2 - 1, side = j() * 0.022;
      q.setFromAxisAngle(UP, -az + j() * 0.011 + (r() < 0.5 ? Math.PI : 0)).multiply(e.setFromAxisAngle(Z, j() * 0.0035)).multiply(e.setFromAxisAngle(X, j() * 0.012));
      m.compose(new Vector3(x + Math.cos(az) * side, y - r() * 0.004, z + Math.sin(az) * side), q, new Vector3(1 + j() * 0.012, 1, 1));
      mesh.setMatrixAt(i, m);
      mesh.setColorAt(i, new Color().setScalar(0.62 + 0.5 * r()).lerp(new Color(0.62, 0.7, 0.66), r() * 0.4));
    });
    mesh.computeBoundingSphere();
    const boards = o.material.userData.uv_board_centers; // 踏板ごとに素材の別の板を割り当てる
    if (boards) mesh.geometry.setAttribute('aUvShift', new InstancedBufferAttribute(Float32Array.from({ length: planks.length * 2 }, (_, i) => (i % 2 ? pick() : boards[Math.floor(pick() * boards.length)] - boards[0])), 2));
    group.add(mesh);
  });
  return { group, count: planks.length };
}

export async function createLandmarks(scene, cam, base, uniforms, library = null) {
  const loader = new GLTFLoader(), cache = new Map(), group = new Group(), lights = [];
  const load = (asset) => { if (!cache.has(asset)) cache.set(asset, loader.loadAsync(base + asset)); return cache.get(asset); };
  await Promise.all(scene.landmarks.map((l) => load(l.asset))); // 並列に読み、以降の組み立て順は固定

  // .glb の材質名がマニフェストにあれば CC0 PBR に差し替える。無ければ埋め込みテクスチャのまま
  const names = new Set();
  for (const l of scene.landmarks) (await load(l.asset)).scene.traverse((o) => { if (o.isMesh && library?.has(o.material.name)) names.add(o.material.name); });
  const sets = new Map(await Promise.all([...names].map(async (n) => [n, await orNull(library.load(n, ASSET_MAPS))])));

  const prepare = (src) => {
    const m = src.clone(), set = sets.get(m.name);
    if (m.transparent) m.depthWrite = false;
    if (!set) {
      for (const k of ['map', 'normalMap', 'roughnessMap']) if (m[k]) m[k].anisotropy = 8;
      return applyAtmosphere(m, uniforms, { key: 'asset' });
    }
    const g = GRADE[m.name] ?? { sat: 1, contrast: 1, normal: 1, rough: 1 }, mean = g.color ? set.mean : new Vector3(1, 1, 1), shift = !!m.userData.uv_board_centers;
    Object.assign(m, { map: set.albedo, normalMap: set.normal_gl, roughnessMap: set.roughness, metalnessMap: null, aoMap: set.ao, roughness: g.rough, metalness: 0 });
    m.normalScale.multiplyScalar(g.normal); // 符号は GLTFLoader が付けた glTF 規約のものを保つ
    if (g.color) m.color.set(g.color);
    return applyAtmosphere(m, uniforms, {
      key: shift ? 'asset-pbr-board' : 'asset-pbr', uniforms: { uAlbedoMean: { value: mean }, uSat: { value: g.sat }, uContrast: { value: g.contrast } },
      fragmentPars: 'uniform vec3 uAlbedoMean; uniform float uSat, uContrast;',
      fragment: { map_fragment: `
        vec3 dcTex = min(pow(texture2D(map, vMapUv).rgb / uAlbedoMean, vec3(uContrast)), vec3(4.0));
        diffuseColor.rgb *= mix(vec3(dot(dcTex, vec3(0.2126, 0.7152, 0.0722))), dcTex, uSat);` },
      ...(shift && { vertexPars: 'attribute vec2 aUvShift;', vertex: 'vMapUv += aUvShift; vNormalMapUv += aUvShift; vRoughnessMapUv += aUvShift; vAoMapUv += aUvShift;' }),
    });
  };
  const info = { pbr: [...sets].filter(([, s]) => s).map(([n]) => n).sort() };
  for (const l of scene.landmarks) {
    const gltf = await load(l.asset);
    if (l.path_ref) { const b = layBoardwalk(gltf, l, cam, prepare); group.add(b.group); info.planks = b.count; continue; }
    const node = gltf.scene.clone(true), size = gltf.scene.children[0].userData.size_m, d = l.dimensions_m, emissive = [];
    if (size) node.scale.set(d.width / size[0], d.height / size[1], d.depth / size[2]);
    node.position.fromArray(l.position);
    node.rotation.y = yawToRotation(l.yaw_deg);
    node.traverse((o) => { if (o.isMesh) { o.material = prepare(o.material); if (o.material.emissive.getHex()) emissive.push([o.material, o.material.emissiveIntensity]); } });
    group.add(node);
    if (l.light) lights.push({ spec: l, node, emissive, home: new Vector3().fromArray(l.position), lamp: new Vector3().fromArray(l.light.position), color: new Color(l.light.color), seed: lights.length * 1.93 + 0.4 });
  }
  // [0] は灯台（光条を持つ）。シェーダー側の並びと一致させる
  lights.sort((a, b) => (b.spec.light.type === 'spot') - (a.spec.light.type === 'spot'));
  lights.forEach((l, i) => { uniforms.uLightHalo.value[i] = l.spec.light.halo_radius_m; });

  // 光条は t=90 に停止位置のカメラへ正対する位相
  const house = lights[0], [ex, , ez] = cam.eye(95), facing = Math.atan2(ex - house.lamp.x, -(ez - house.lamp.z));
  /** eye: カメラ位置, visibility: 視程 m */
  const update = (t, eye, visibility) => {
    lights.forEach((l, i) => {
      const { light, bob } = l.spec, pos = uniforms.uLightPos.value[i], col = uniforms.uLightCol.value[i];
      let k;
      pos.copy(l.lamp);
      if (light.animation.type === 'rotating_beam') {
        const az = facing + TAU * (t - 90) / light.animation.period_sec;
        k = 1 - light.animation.depth * (0.5 - 0.5 * Math.cos(az - facing));
        uniforms.uBeamDir.value.set(Math.sin(az), -0.045, -Math.cos(az)).normalize();
        uniforms.uBeamCol.value.copy(l.color).multiplyScalar(light.relative_intensity);
      } else k = flicker(light.animation, t, l.seed);
      if (bob) {
        const w = TAU * t / bob.period_sec, s = l.seed;
        const dx = bob.drift_m * (0.7 * Math.sin(w * 0.23 + s) + 0.3 * Math.sin(w * 0.41 + s * 2)), dz = bob.drift_m * (0.7 * Math.cos(w * 0.19 + s * 1.7) + 0.3 * Math.sin(w * 0.37 + s * 3)), dy = bob.amplitude_m * Math.sin(w + s);
        l.node.position.set(l.home.x + dx, l.home.y + dy - 0.035, l.home.z + dz); // 喫水 3.5cm
        l.node.rotation.set(0.05 * Math.sin(w + s + 0.9), yawToRotation(l.spec.yaw_deg) + 0.12 * Math.sin(w * 0.17 + s), 0.06 * Math.sin(w * 0.83 + s), 'YXZ');
        pos.x += dx; pos.y += dy; pos.z += dz;
      }
      // 強い光源は物体よりも霧を透けて見えるため、視程の外にある灯りは仕様どおり伏せておく
      // （Act 2 で灯台を隠し、Act 3 で霧がほどけるのに合わせて灯がともって見える）
      const ratio = pos.distanceTo(eye) / visibility, x = Math.min(1, Math.max(0, (1.7 - ratio) / 0.7)), reveal = x * x * (3 - 2 * x);
      k *= reveal;
      if (i === 0) { info.lighthouseReveal = reveal; uniforms.uBeamCol.value.multiplyScalar(reveal); }
      col.copy(l.color).multiplyScalar(light.relative_intensity * k * (i === 0 ? 1.5 : 4.2));
      for (const [m, e] of l.emissive) m.emissiveIntensity = e * k;
    });
  };
  return { group, update, info };
}
