import { DataTexture, DataUtils, HalfFloatType, LinearFilter, Matrix4, Mesh, PerspectiveCamera, PlaneGeometry, RedFormat, ShaderMaterial, Vector3, WebGLRenderTarget } from 'three';
import { ATMOSPHERE_GLSL } from '../glsl/atmosphere.js';
import { displayColor } from '../core/color.js';

export function createWater(scene, field, textures, uniforms) {
  const w = scene.water, target = new WebGLRenderTarget(4, 4, { type: HalfFloatType, samples: 4 });
  const heights = new DataTexture(Uint16Array.from(field.h, (v) => DataUtils.toHalfFloat(v)), field.res, field.res, RedFormat, HalfFloatType);
  heights.magFilter = heights.minFilter = LinearFilter; heights.needsUpdate = true;
  const a = w.wave_direction_deg * Math.PI / 180;

  const material = new ShaderMaterial({
    transparent: true, depthWrite: false,
    uniforms: {
      ...uniforms, tHeight: { value: heights }, tRipple: { value: textures.ripple }, tReflection: { value: target.texture }, uReflectionMatrix: { value: new Matrix4() },
      uDeep: { value: displayColor(w.deep_color) }, uShallow: { value: displayColor(w.shallow_color) },
      uWave: { value: [w.wave_height_m, w.wave_length_m, w.wave_speed_mps, w.roughness] }, uWaveDir: { value: [Math.sin(a), -Math.cos(a)] }, uSize: { value: field.size },
    },
    vertexShader: /* glsl */`
      varying vec3 vWorldPos;
      void main() { vec4 p = modelMatrix * vec4(position, 1.0); vWorldPos = p.xyz; gl_Position = projectionMatrix * viewMatrix * p; }`,
    fragmentShader: /* glsl */`
      #include <common>
      ${ATMOSPHERE_GLSL}
      uniform sampler2D tHeight, tRipple, tReflection;
      uniform mat4 uReflectionMatrix;
      uniform vec3 uDeep, uShallow; uniform vec4 uWave; uniform vec2 uWaveDir; uniform float uSize;
      varying vec3 vWorldPos;

      // 重力波の分散 (速度 ∝ √λ) に従ううねり。画素より細かい波は消し、その分散を粗さへ渡す
      void swell(vec2 p, float ang, float len, float amp, float phase, inout vec2 g, inout float h, inout float lost) {
        float s = sin(ang), c = cos(ang); vec2 d = vec2(uWaveDir.x * c - uWaveDir.y * s, uWaveDir.x * s + uWaveDir.y * c);
        float k = 6.2831853 / len, x = dot(p, d) * k - uTime * uWave.z * sqrt(len / uWave.y) * k + phase;
        float keep = 1.0 - smoothstep(0.7, 2.6, fwidth(dot(p, d) * k));
        g += d * (amp * k * cos(x) * keep); h += amp * sin(x); lost += 0.5 * amp * amp * k * k * (1.0 - keep * keep);
      }

      void main() {
        vec3 P = vWorldPos, toEye = cameraPosition - P; float dist = length(toEye); vec3 V = toEye / dist;
        vec2 g = vec2(0.0); float h = 0.0, lost = 0.0, A = uWave.x * 0.5, L = uWave.y;
        vec2 q = P.xz + (texture2D(uNoise, P.xz * 0.013).rg - 0.5) * 7.0; // 波峰を真っ直ぐ揃えない
        swell(q, 0.0, L, A * 0.55, 0.0, g, h, lost);
        swell(q, 0.42, L * 0.63, A * 0.30, 1.7, g, h, lost);
        swell(q, -0.61, L * 0.41, A * 0.19, 4.1, g, h, lost);
        swell(q, 1.05, L * 0.27, A * 0.10, 2.3, g, h, lost);
        float calm = 0.45 + 0.75 * smoothstep(0.25, 0.8, texture2D(uNoise, P.xz * 0.006 + uTime * 0.0012).g); // 凪と風紋の濃淡
        vec2 t1 = P.xz * 0.115 - uWaveDir * uTime * 0.034, t2 = P.zx * 0.31 + vec2(uTime * 0.041, -uTime * 0.027);
        vec2 r1 = texture2D(tRipple, t1).rg * 2.0 - 1.0, r2 = texture2D(tRipple, t2).rg * 2.0 - 1.0;
        g = g * 0.8 + (r1 * 0.075 + r2 * 0.05) * calm;
        float far = smoothstep(20.0, 160.0, dist);
        float alpha = clamp(uWave.w * uWave.w + sqrt(lost) * 0.5 + 0.045 * far, 0.02, 0.3);
        vec3 N = normalize(vec3(-g.x, 1.0, -g.y));
        float nv = max(dot(N, V), 0.03), F = 0.02 + 0.98 * pow(1.0 - nv, 5.0) / (1.0 + 4.0 * alpha);

        vec3 R = reflect(-V, N); R.y = abs(R.y) + 0.02 + alpha * 0.35; R = normalize(R);
        vec3 sky = dcFoggedSky(P, R);
        // 平面反射（断崖・灯台・岩礁）。縦に伸ばして波の揺らぎでほどく
        vec4 pr = uReflectionMatrix * vec4(P, 1.0); vec2 uv = pr.xy / pr.w + vec2(g.x, g.y * 1.6) * 0.16;
        vec4 refl = vec4(0.0); float spread = 0.010 + 0.05 * alpha;
        for (int i = -3; i <= 3; i++) { float f = float(i); refl += texture2D(tReflection, uv + vec2(g.y * 0.004 * f, spread * f * 0.6)) * exp(-f * f * 0.22); }
        refl /= 3.7327;
        vec3 mirror = sky * (1.0 - refl.a) + refl.rgb;

        vec2 huv = P.xz / uSize + 0.5;
        // 地形の外は heightExtended と同じ減衰で沖へ沈める（端の陸地を引き延ばさない）
        float outside = length(max(abs(P.xz) - uSize * 0.5, 0.0));
        float depth = h * 0.8 - mix(texture2D(tHeight, huv).r, -6.0, smoothstep(50.0, 230.0, outside));
        float light = mix(0.75, 1.15, dcGlowAzimuth(-V));
        vec3 body = mix(uDeep, uShallow, exp(-max(depth, 0.0) * 0.42)) * light;
        vec3 c = mix(body, mirror, F);

        // 岸の泡: 寄せる縁に沿った薄い白
        vec2 fp = P.xz * 0.55 + g * 0.5;
        float lace = texture2D(uNoise, fp + uTime * 0.01).b * 0.6 + texture2D(uNoise, fp * 2.7 - uTime * 0.014).a * 0.4;
        float edge = depth + 0.18 * sin(uTime * 0.55 + texture2D(uNoise, P.xz * 0.03).r * 12.0);
        float foam = smoothstep(1.0, 0.1, edge) * smoothstep(0.52, 0.78, lace + 0.24 * smoothstep(0.45, 0.0, edge));
        c = mix(c, uFogColor * 1.05, foam * 0.5);

        // 灯台と入江の灯り: 波面の微小面分布 (GGX) で縦に伸びて揺れる光路
        for (int i = 0; i < DC_LIGHTS; i++) {
          vec3 l = uLightPos[i] - P; float d2 = dot(l, l), d = sqrt(d2); l /= d;
          vec3 H = normalize(l + V); float nh = max(dot(N, H), 0.0), a2 = (alpha + 0.035) * (alpha + 0.035), k = nh * nh * (a2 - 1.0) + 1.0;
          float D = a2 / (3.14159 * k * k), Fh = 0.02 + 0.98 * pow(1.0 - max(dot(H, V), 0.0), 5.0);
          float size = i == 0 ? 26.0 : 1.0; // 灯台はレンズで集光された強い光源
          c += uLightCol[i] * size * D * Fh * max(l.y, 0.0) / (max(l.y, 0.02) + nv) * 0.5 / (d2 + 0.25) * 3.14159;
          c += uLightCol[i] * uShallow * 0.9 * exp(-d / (uLightHalo[i] * 0.9)) / (d2 + 0.5) * step(0.5, float(i)); // 直下の水が透ける明るみ
        }

        float opacity = clamp((1.0 - exp(-max(depth, 0.0) * 1.9)) + F * 0.6 + foam * 0.5, 0.0, 1.0) * smoothstep(-0.02, 0.14, depth);
        gl_FragColor = vec4(dcApplyFog(c, P), opacity);
      }`,
  });
  const mesh = new Mesh(new PlaneGeometry(6000, 6000).rotateX(-Math.PI / 2), material);
  mesh.renderOrder = 2; mesh.frustumCulled = false;

  const mirror = new PerspectiveCamera(), dir = new Vector3(), bias = new Matrix4().set(0.5, 0, 0, 0.5, 0, 0.5, 0, 0.5, 0, 0, 0.5, 0.5, 0, 0, 0, 1);
  return {
    mesh, target,
    setSize(width, height) { target.setSize(Math.max(4, width >> 1), Math.max(4, height >> 1)); },
    /** y=0 で折り返したカメラから反射像を描く。hidden は反射に含めない物体 */
    renderReflection(renderer, scene3, camera, hidden) {
      camera.updateMatrixWorld();
      camera.getWorldDirection(dir);
      mirror.position.copy(camera.position); mirror.position.y *= -1;
      mirror.up.set(0, 1, 0).applyQuaternion(camera.quaternion); mirror.up.y *= -1;
      mirror.lookAt(mirror.position.x + dir.x, mirror.position.y - dir.y, mirror.position.z + dir.z);
      mirror.updateMatrixWorld();
      mirror.projectionMatrix.copy(camera.projectionMatrix); mirror.projectionMatrixInverse.copy(camera.projectionMatrixInverse);
      material.uniforms.uReflectionMatrix.value.copy(bias).multiply(mirror.projectionMatrix).multiply(mirror.matrixWorldInverse);
      const visible = hidden.map((o) => o.visible);
      hidden.forEach((o) => { o.visible = false; });
      uniforms.uReflectPass.value = 1;
      renderer.setRenderTarget(target); renderer.setClearColor(0x000000, 0); renderer.clear();
      renderer.render(scene3, mirror);
      renderer.setRenderTarget(null);
      uniforms.uReflectPass.value = 0;
      hidden.forEach((o, i) => { o.visible = visible[i]; });
    },
  };
}
