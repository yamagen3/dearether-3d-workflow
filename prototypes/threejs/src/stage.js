// シーン一式を組み立て、時刻 t だけから1フレームを描く。UI や実時間には依存しない。
import { Color, DirectionalLight, HemisphereLight, PerspectiveCamera, Scene, WebGLRenderer } from 'three';
import { CameraPath, Timeline } from './core/cameraPath.js';
import { createAtmosphereUniforms } from './glsl/atmosphere.js';
import { createPost } from './post.js';
import { Heightfield, routeDistanceField } from './world/heightfield.js';
import { createLandmarks } from './world/landmarks.js';
import { loadPbrLibrary, orNull } from './world/pbr.js';
import { createSky } from './world/sky.js';
import { createTerrain } from './world/terrain.js';
import { createTextures } from './world/textures.js';
import { createGrass, createScatterRocks } from './world/vegetation.js';
import { createWater } from './world/water.js';

const BAKE = 513, RAD = Math.PI / 180;

/** 地形の面 → マニフェストの材質 ID */
const TERRAIN_MATERIALS = { rock: 'wet_rock', soil: 'damp_grass_soil', gravel: 'wet_gravel' };

async function packTerrain(library) {
  const slots = Object.entries(TERRAIN_MATERIALS);
  if (!slots.every(([, id]) => library?.has(id))) return null;
  const packed = await orNull(Promise.all(slots.map(([, id]) => library.pack(id))));
  return packed && Object.fromEntries(slots.map(([slot], i) => [slot, packed[i]]));
}

export async function createStage(canvas, base, { terrainSegments = 512, grassDensity = 1, supersample = 1, pbr = true, wallDetail = true, onProgress = () => {} } = {}) {
  const get = async (path, as) => { const r = await fetch(base + path); if (!r.ok) throw new Error(`${path} を読み込めません (${r.status})`); return r[as](); };
  const spec = await get('scene_spec.json', 'json');
  const [camSpec, terrainSpec, heightPng, surfacePng] = await Promise.all([get(spec.camera_path, 'json'), get(spec.terrain.spec, 'json'), get(spec.terrain.heightmap, 'arrayBuffer'), get(spec.terrain.surface_map, 'arrayBuffer')]);
  onProgress('質感を読み込んでいます');
  const t0 = performance.now(), library = pbr ? await loadPbrLibrary(base) : null, terrainPbr = await packTerrain(library), textureMs = performance.now() - t0;
  onProgress('地形を読み解いています');
  await new Promise((r) => setTimeout(r));

  const cam = new CameraPath(camSpec), timeline = new Timeline(spec);
  const field = new Heightfield(terrainSpec, heightPng, surfacePng), route = routeDistanceField(cam);
  const textures = createTextures(), bake = field.bake(BAKE, route.distance), uniforms = createAtmosphereUniforms(spec, textures);

  const renderer = new WebGLRenderer({ canvas, antialias: false, powerPreference: 'high-performance' });
  renderer.info.autoReset = false;
  const scene = new Scene(), camera = new PerspectiveCamera(48, 16 / 9, 0.08, 4000);

  // 光: 空からの環境光が主、東の薄明を表す弱い補助光が従
  const { ambient, key } = spec.lighting, gain = 2.6;
  const calm = (hex) => { const c = new Color(hex), l = 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b; return c.lerp(new Color(l, l, l), 0.3); }; // ACES で青が飽和しすぎるのを抑える
  scene.add(new HemisphereLight(calm(ambient.sky_color), ambient.ground_color, Math.PI * gain * ambient.relative_intensity));
  const dir = new DirectionalLight(key.color, Math.PI * gain * key.relative_intensity * 1.6), az = key.azimuth_deg * RAD, el = key.elevation_deg * RAD;
  dir.position.set(Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el));
  scene.add(dir);

  onProgress('岬を組み立てています');
  const terrain = createTerrain(field, textures, bake, BAKE, uniforms, terrainSegments, route.distance, terrainPbr, wallDetail);
  const landmarks = await createLandmarks(spec, cam, base, uniforms, library);
  const grass = createGrass(spec, field, route, bake, BAKE, uniforms, grassDensity), rocks = createScatterRocks(field, route, textures, uniforms);
  const sky = createSky(spec, uniforms), water = createWater(spec, field, textures, uniforms);
  scene.add(terrain, landmarks.group, grass, rocks, sky, water.mesh);
  const post = createPost(renderer, scene, camera, spec);

  const state = { t: 0, frame: 0, width: 0, height: 0 };

  function setSize(width, height) {
    Object.assign(state, { width, height });
    renderer.setPixelRatio(1); renderer.setSize(width, height, false);
    post.composer.setPixelRatio(supersample); post.composer.setSize(width, height);
    water.setSize(width * supersample, height * supersample);
    camera.aspect = width / height;
  }

  function evaluate(t) {
    const p = cam.pose(t);
    camera.position.fromArray(p.position); camera.up.set(0, 1, 0); camera.lookAt(...p.target);
    camera.rotateZ(-p.rollDeg * RAD); // 右へ振れたとき右へ傾く
    camera.fov = p.fov; camera.updateProjectionMatrix(); camera.updateMatrixWorld();
    const visibility = timeline.fogVisibility(t);
    uniforms.uTime.value = t;
    uniforms.uFog.value.x = 3.912 / visibility;
    uniforms.uClear.value = Math.min(1, Math.max(0, (visibility - 40) / 180)); // 霧の晴れ具合 0..1
    landmarks.update(t, camera.position, visibility);
    return p;
  }

  /** 時刻 t の1枚を描く。同じ t・同じ解像度なら常に同じ画になる */
  function render(t, fps = spec.fps) {
    t = Math.min(spec.duration_sec, Math.max(0, t));
    state.t = t; state.frame = Math.round(t * fps);
    evaluate(t);
    renderer.info.reset();
    if (t > 45) water.renderReflection(renderer, scene, camera, [water.mesh, sky, grass, rocks]);
    post.set(timeline.fade(t), state.frame);
    post.composer.render(0);
  }

  const surfaceName = (id) => terrainSpec.surface_materials.find((m) => m.id === id)?.name ?? null;

  function getState() {
    const { t } = state, p = cam.pose(t), act = timeline.act(t), feet = cam.bipedalState(t), { activeStep: step, pivotFoot } = feet;
    // 地表は直前に着地した足の実際の接地面。最初の着地前は軸足が立っている場所の地表
    const stand = pivotFoot && feet[`${pivotFoot}FootPos`], id = step?.surface_id ?? (stand ? field.surfaceId(stand[0], stand[2]) : cam.surfaceId(t));
    return {
      time: t, frame: state.frame, width: state.width, height: state.height, duration: spec.duration_sec, fps: spec.fps, totalFrames: spec.total_frames,
      act: act.act, actId: act.id, actTitle: act.title, surfaceId: id, surface: step?.surface ?? surfaceName(id), surfaceFoot: step?.foot ?? pivotFoot,
      footstep: cam.stepIndex(t) + 1, footstepTotal: cam.steps.length, foot: step?.foot ?? null,
      leftFoot: feet.leftFootPos, rightFoot: feet.rightFootPos, pivotFoot, swingFoot: feet.swingFoot, nextLanding: feet.nextLanding, activeStep: step,
      fogVisibility: timeline.fogVisibility(t), fade: timeline.fade(t), lighthouseReveal: landmarks.info.lighthouseReveal, speed: cam.speed(t),
      camera: { position: p.position, target: p.target, fov: p.fov, rollDeg: p.rollDeg, basePosition: cam.eye(t), groundY: p.groundY },
      stats: { grassTufts: grass.userData.count, grassBlades: grass.userData.blades, planks: landmarks.info.planks, triangles: renderer.info.render.triangles, calls: renderer.info.render.calls, textures: renderer.info.memory.textures, terrainPbr: !!terrainPbr, assetPbr: landmarks.info.pbr, textureMs: Math.round(textureMs) },
    };
  }

  return { spec, cam, timeline, field, terrain, renderer, scene, camera, setSize, render, getState };
}
