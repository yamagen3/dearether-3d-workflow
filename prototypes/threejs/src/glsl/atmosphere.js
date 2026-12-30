// 空・霧・灯りの散乱。地形・海・草・アセット・空のすべてがこの1つの関数群を通る。
import { Color, Vector3 } from 'three';
import { displayColor } from '../core/color.js';

export const LIGHT_COUNT = 6;

/** 全マテリアルが同じ uniform オブジェクトを共有する */
export function createAtmosphereUniforms(scene, textures) {
  const { sky, fog, lighting } = scene, az = sky.glow_azimuth_deg * Math.PI / 180, rad = Math.PI / 180;
  return {
    uTime: { value: 0 },
    uReflectPass: { value: 0 },
    uNoise: { value: textures.noise },
    uZenith: { value: displayColor(sky.zenith_color) },
    uGlow: { value: displayColor(sky.horizon_glow_color) },
    uOpposite: { value: displayColor(sky.horizon_opposite_color) },
    uGlowDir: { value: new Vector3(Math.sin(az), 0, -Math.cos(az)) },
    uGlowShape: { value: new Vector3(sky.glow_width_deg * rad * 0.5, sky.glow_height_deg * rad, 0) },
    uFogColor: { value: displayColor(fog.color) },
    uInscatter: { value: displayColor(fog.inscatter_color) },
    uFog: { value: new Vector3(3.912 / fog.visibility_m, fog.height_falloff_per_m, fog.height_base_m) },
    uClear: { value: 0 },
    uGround: { value: new Color(lighting.ambient.ground_color) },
    uLightPos: { value: Array.from({ length: LIGHT_COUNT }, () => new Vector3()) },
    uLightCol: { value: Array.from({ length: LIGHT_COUNT }, () => new Color(0, 0, 0)) },
    uLightHalo: { value: new Array(LIGHT_COUNT).fill(1) },
    uBeamDir: { value: new Vector3(1, 0, 0) },
    uBeamCol: { value: new Color(0, 0, 0) },
  };
}

export const ATMOSPHERE_GLSL = /* glsl */`
#define DC_LIGHTS ${LIGHT_COUNT}
uniform float uTime, uReflectPass, uClear;
uniform sampler2D uNoise;
uniform vec3 uZenith, uGlow, uOpposite, uGlowDir, uGlowShape, uFogColor, uInscatter, uFog, uGround;
uniform vec3 uLightPos[DC_LIGHTS];
uniform vec3 uLightCol[DC_LIGHTS];
uniform float uLightHalo[DC_LIGHTS];
uniform vec3 uBeamDir, uBeamCol;

// 東の薄明の方位の重み。薄藤の芯と、空全体へ淡く回り込む裾
float dcGlowAzimuth(vec3 d) {
  float c = dot(d.xz, uGlowDir.xz) / max(length(d.xz), 1e-4);
  float a = acos(clamp(c, -1.0, 1.0)) / uGlowShape.x;
  return 0.82 * exp(-a * a * 1.1) + 0.18 * (0.5 + 0.5 * c);
}

// 雲と星を除いた空の放射輝度
vec3 dcSky(vec3 d) {
  float e = asin(clamp(d.y, 0.0, 1.0)), az = dcGlowAzimuth(d);
  vec3 c = mix(uOpposite, uZenith, 1.0 - exp(-e * 2.6));
  c = mix(c, uGlow, az * exp(-pow(e / uGlowShape.y, 1.15)));
  return mix(c, uInscatter, 0.16 * az * exp(-e * 2.2)); // 光芒の上に残る広い白み
}

vec3 dcFogColor(vec3 d) {
  float az = dcGlowAzimuth(d);
  vec3 c = mix(uFogColor, uInscatter, az * 0.85);
  // 晴れるほど、遠くの霧は背後の水平線の空へ収束する（水平線の継ぎ目を消す）
  return mix(c, dcSky(vec3(d.x, 0.0, d.z)), 0.62 * uClear) * (1.0 + 0.10 * clamp(d.y, -0.6, 0.8));
}

// 指数高さ霧の光学的厚み（解析積分）。 density(y) = sigma * exp(-k (y - base))
float dcOpticalDepth(vec3 ro, vec3 rd, float dist) {
  float k = uFog.y, y0 = max(ro.y - uFog.z, 0.0), x = k * rd.y * dist;
  float f = abs(x) < 1e-3 ? 1.0 - 0.5 * x : (1.0 - exp(-clamp(x, -30.0, 30.0))) / x;
  return uFog.x * exp(-k * y0) * dist * f;
}

float dcMist(vec3 p) { // 漂う濃淡。平均 1
  vec2 q = p.xz * 0.011 + uTime * vec2(0.0042, 0.0024);
  return 0.72 + 0.56 * texture2D(uNoise, q + p.y * 0.006).r;
}

// 灯りの霧中散乱。点光源は 1/r^2 の視線積分の閉形式、光条は軸との最近接距離のガウス近似
vec3 dcAirlight(vec3 ro, vec3 rd, float dist) {
  vec3 sum = vec3(0.0);
  float dens = uFog.x * exp(-uFog.y * max(ro.y, 0.0)), amount = 0.35 + 16.0 * dens;
  for (int i = 0; i < DC_LIGHTS; i++) {
    vec3 l = uLightPos[i] - ro;
    float R = uLightHalo[i], b = dot(l, rd), h = sqrt(max(dot(l, l) - b * b, 0.0) + R * R * 0.0016), len = length(l);
    float a = (atan((dist - b) / h) + atan(b / h)) / h;
    sum += uLightCol[i] * a * R * exp(-h * h / (R * R) - 0.9 * h / R - dcOpticalDepth(ro, l / len, len)) * 0.0105 * amount;
  }
  vec3 w = ro - uLightPos[0];
  float b = dot(rd, uBeamDir), d = dot(rd, w), e = dot(uBeamDir, w), den = max(1.0 - b * b, 0.004);
  float s = clamp((e - b * d) / den, 0.0, 150.0), t = dot(uLightPos[0] + uBeamDir * s - ro, rd);
  float width = 0.55 + s * 0.075, t2 = clamp(t, 0.0, dist);
  vec3 g = ro + rd * t2 - uLightPos[0] - uBeamDir * s;
  float beam = exp(-dot(g, g) / (width * width)) / (width * sqrt(den + 0.03)) * exp(-s * (0.016 + dens)) * smoothstep(-2.0, 6.0, dist - t);
  return sum + uBeamCol * beam * amount * 0.035 * exp(-dcOpticalDepth(ro, rd, max(t2, 0.0)));
}

// 反射パスでは水面を抜けた点から先だけを霧の光路とする（手前の分は水面シェーダーが足す）
vec3 dcRayOrigin(vec3 wp) {
  if (uReflectPass < 0.5) return cameraPosition;
  vec3 v = wp - cameraPosition;
  return cameraPosition + v * clamp(-cameraPosition.y / max(v.y, 1e-3), 0.0, 1.0);
}

vec3 dcApplyFog(vec3 color, vec3 wp) {
  vec3 ro = dcRayOrigin(wp), v = wp - ro;
  float dist = max(length(v), 1e-3);
  vec3 rd = v / dist;
  float T = exp(-dcOpticalDepth(ro, rd, dist) * dcMist(ro + rd * min(dist, 45.0)));
  return mix(dcFogColor(rd), color, T) + dcAirlight(ro, rd, dist);
}

// 空の画素に掛かる霧。霧層の水平方向の広がりは有限とみなし、晴れた幕では水平線の色を残す
float dcSkyTransmittance(vec3 ro, vec3 rd) {
  return exp(-dcOpticalDepth(ro, rd, mix(900.0, 105.0, uClear)) * dcMist(ro + rd * 45.0));
}
vec3 dcFoggedSky(vec3 ro, vec3 rd) { return mix(dcFogColor(rd), dcSky(rd), dcSkyTransmittance(ro, rd)); }

// 粗さでぼかした環境（濡れた面の間接スペキュラ用）
vec3 dcEnvironment(vec3 p, vec3 r, float rough) {
  vec3 up = normalize(vec3(r.x, max(r.y, 0.0) + 0.06 + rough * 0.45, r.z));
  return mix(uGround * 0.25, dcFoggedSky(p, up), smoothstep(-0.12 - rough * 0.7, 0.12 + rough * 0.7, r.y));
}
`;

/** MeshStandardMaterial へ共通の霧・環境反射・灯りを差し込む。hooks で地形や草の固有処理を足す。 */
export function applyAtmosphere(material, uniforms, hooks = {}) {
  const key = hooks.key ?? 'asset';
  material.customProgramCacheKey = () => `dc-${key}`;
  material.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, uniforms, hooks.uniforms);
    const swap = (stage, chunk, code) => {
      const token = `#include <${chunk}>`;
      if (!shader[stage].includes(token)) throw new Error(`シェーダーチャンク ${chunk} が見つかりません（three.js の版を確認）`);
      shader[stage] = shader[stage].replace(token, code.replace('@', token));
    };
    swap('vertexShader', 'common', `@\nvarying vec3 vWorldPos;\n${hooks.vertexPars ?? ''}`);
    if (hooks.vertexNormal) swap('vertexShader', 'beginnormal_vertex', `@\n${hooks.vertexNormal}`);
    if (hooks.vertex) swap('vertexShader', 'begin_vertex', `@\n${hooks.vertex}`);
    swap('vertexShader', 'project_vertex', `@
      vec4 dcWorld = vec4(transformed, 1.0);
      #ifdef USE_INSTANCING
        dcWorld = instanceMatrix * dcWorld;
      #endif
      vWorldPos = (modelMatrix * dcWorld).xyz;`);
    swap('fragmentShader', 'common', `@\nvarying vec3 vWorldPos;\n${ATMOSPHERE_GLSL}\n${hooks.fragmentPars ?? ''}`);
    swap('fragmentShader', 'clipping_planes_fragment', `@
      if (uReflectPass > 0.5 && vWorldPos.y < 0.0) discard;
      float dcAO = 1.0, dcKeyVis = 1.0;
      vec3 dcN = vec3(0.0, 1.0, 0.0);`);
    swap('fragmentShader', 'lights_fragment_maps', `@
      vec3 dcWN = normalize((vec4(normal, 0.0) * viewMatrix).xyz);
      radiance = dcEnvironment(vWorldPos, reflect(normalize(vWorldPos - cameraPosition), dcWN), material.roughness);`);
    swap('fragmentShader', 'lights_fragment_end', `@
      // 固有処理 (hooks.fragment) は共通処理の直前（チャンク直後）に入る
      reflectedLight.indirectDiffuse *= dcAO;
      reflectedLight.indirectSpecular *= dcAO * dcAO;
      reflectedLight.directDiffuse *= dcKeyVis;
      reflectedLight.directSpecular *= dcKeyVis;
      for (int i = 0; i < DC_LIGHTS; i++) { // 灯台とランタンの照り返し
        vec3 l = uLightPos[i] - vWorldPos;
        float d2 = dot(l, l);
        reflectedLight.directDiffuse += diffuseColor.rgb * uLightCol[i] * (0.25 + 0.75 * max(dot(dcWN, l) / sqrt(d2), 0.0)) / (d2 + 0.6) * exp(-d2 / (uLightHalo[i] * uLightHalo[i] * 16.0));
      }`);
    for (const [chunk, code] of Object.entries(hooks.fragment ?? {})) swap('fragmentShader', chunk, code);
    swap('fragmentShader', 'fog_fragment', 'gl_FragColor.rgb = dcApplyFog(gl_FragColor.rgb, vWorldPos);');
  };
  return material;
}
