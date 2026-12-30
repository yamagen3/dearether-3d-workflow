// ブラウザ側で動く検証用の補助。地形を真上から描き、画面に出ている材質の ID を GPU から読み取る
import { Color, FloatType, NearestFilter, OrthographicCamera, Scene, WebGLRenderTarget } from 'three';

const SLOT_ID = [1, 2, 3, 4]; // RGBA = (岩, 草土, 砂利, 木道)

/** points: [[x, z], ...] → 各点で最も濃く見えている材質の ID */
export function visibleSurfaces({ renderer, terrain }, points) {
  const target = new WebGLRenderTarget(1, 1, { type: FloatType, minFilter: NearestFilter, magFilter: NearestFilter }), px = new Float32Array(4), ids = [];
  const scene = new Scene(), camera = new OrthographicCamera(-0.01, 0.01, 0.01, -0.01, 0.1, 60), parent = terrain.parent, probe = terrain.userData.surfaceProbe;
  scene.background = new Color(0); scene.add(terrain); probe.value = 1;
  camera.up.set(0, 0, -1);
  renderer.setRenderTarget(target);
  for (const [x, z] of points) {
    camera.position.set(x, 50, z); camera.lookAt(x, 0, z); camera.updateMatrixWorld();
    renderer.render(scene, camera);
    renderer.readRenderTargetPixels(target, 0, 0, 1, 1, px);
    ids.push(SLOT_ID[px.indexOf(Math.max(...px))]);
  }
  renderer.setRenderTarget(null); probe.value = 0; parent.add(terrain); target.dispose();
  return ids;
}
