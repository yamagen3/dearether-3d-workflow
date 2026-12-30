import { Color, Matrix3, Vector3 } from 'three';

// three.js の ACESFilmicToneMapping の逆関数。
// scene_spec の空・霧・海の色は「画面でこう見えてほしい色」なので、トーンマップ後に
// 指定の sRGB 値へ戻るシーンリニア値へ変換して使う（ACES で沈む・色が転ぶのを防ぐ）。
const IN = new Matrix3().set(0.59719, 0.35458, 0.04823, 0.076, 0.90834, 0.01566, 0.0284, 0.13383, 0.83777).invert();
const OUT = new Matrix3().set(1.60475, -0.53108, -0.07367, -0.10208, 1.10813, -0.00605, -0.00327, -0.07276, 1.07602).invert();
const unfit = (y) => {
  const a = 1 - 0.983729 * y, b = 0.0245786 - 0.432951 * y, c = -(0.000090537 + 0.238081 * y);
  return (-b + Math.sqrt(b * b - 4 * a * c)) / (2 * a);
};

export function displayColor(hex) {
  const c = new Color(hex), v = new Vector3(c.r, c.g, c.b).applyMatrix3(OUT);
  v.set(unfit(v.x), unfit(v.y), unfit(v.z)).applyMatrix3(IN).multiplyScalar(0.6);
  return new Color(Math.max(0, v.x), Math.max(0, v.y), Math.max(0, v.z));
}
