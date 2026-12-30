import { BackSide, Mesh, ShaderMaterial, SphereGeometry } from 'three';
import { ATMOSPHERE_GLSL } from '../glsl/atmosphere.js';
import { displayColor } from '../core/color.js';

export function createSky(scene, uniforms) {
  const { sky, wind } = scene, a = wind.direction_deg * Math.PI / 180;
  const material = new ShaderMaterial({
    side: BackSide, depthWrite: false,
    uniforms: { ...uniforms, uCloudColor: { value: displayColor(sky.cloud_color) }, uCloud: { value: sky.cloud_cover }, uStars: { value: sky.star_visibility }, uDrift: { value: [Math.sin(a) * 0.0011, -Math.cos(a) * 0.0011] } },
    vertexShader: /* glsl */`
      varying vec3 vDir;
      void main() {
        vDir = position;
        gl_Position = (projectionMatrix * vec4(mat3(viewMatrix) * position, 1.0)).xyww; // 常に最遠
      }`,
    fragmentShader: /* glsl */`
      #include <common>
      ${ATMOSPHERE_GLSL}
      uniform vec3 uCloudColor; uniform float uCloud, uStars; uniform vec2 uDrift;
      varying vec3 vDir;
      float hash(vec3 p) { p = fract(p * 0.3183099 + vec3(0.71, 0.113, 0.419)); p *= 17.0; return fract(p.x * p.y * p.z * (p.x + p.y + p.z)); }
      float stars(vec3 d) { // 立方体面の格子に疎に置く。大きさは画素幅に合わせて明滅させない
        vec3 a = abs(d); vec2 uv; float f;
        if (a.x > a.y && a.x > a.z) { uv = d.yz / a.x; f = sign(d.x); } else if (a.y > a.z) { uv = d.xz / a.y; f = 2.0 * sign(d.y); } else { uv = d.xy / a.z; f = 3.0 * sign(d.z); }
        uv *= 46.0; vec2 c = floor(uv); float r = hash(vec3(c, f));
        if (r < 0.90) return 0.0;
        vec2 o = vec2(hash(vec3(c, f + 7.0)), hash(vec3(c, f + 13.0))) * 0.7 + 0.15;
        float w = max(length(fwidth(d)) * 46.0 * 0.62, 0.03), q = length(uv - c - o) / w;
        return exp(-q * q) * pow((r - 0.90) * 10.0, 3.0);
      }
      void main() {
        vec3 d = normalize(vDir), ro = cameraPosition;
        vec3 c = dcSky(d);
        float up = max(d.y, 0.0);
        if (d.y > 0.0) {
          // 薄い層雲: 平面へ投影し、水平線近くは圧縮されて帯になる
          vec2 q = d.xz / (d.y + 0.11) * 0.075 + uTime * uDrift;
          vec2 warp = vec2(texture2D(uNoise, q * 0.7).g, texture2D(uNoise, q * 0.7 + 0.5).r) - 0.5;
          float n = texture2D(uNoise, q * vec2(1.0, 1.7) + warp * 0.22).r * 0.68 + texture2D(uNoise, q * 3.1 + warp * 0.35).g * 0.32;
          float cover = smoothstep(1.0 - uCloud * 1.55, 1.12 - uCloud * 0.55, n) * smoothstep(0.015, 0.14, d.y);
          float az = dcGlowAzimuth(d);
          vec3 lit = mix(uCloudColor, uGlow * 0.82, az * exp(-up * 4.6) * 0.62); // 東の低い雲だけ下から薄藤に染まる
          c += vec3(0.75, 0.86, 1.0) * stars(d) * uStars * 2.6 * smoothstep(0.12, 0.5, d.y) * (1.0 - az * exp(-up * 3.0)) * (1.0 - cover);
          c = mix(c, lit, cover * 0.62);
        }
        c = mix(dcFogColor(d), c, dcSkyTransmittance(ro, d));
        gl_FragColor = vec4(c + dcAirlight(ro, d, 600.0), 1.0);
      }`,
  });
  const mesh = new Mesh(new SphereGeometry(10, 48, 32), material);
  mesh.frustumCulled = false; mesh.renderOrder = 1; // 不透明物の後に描いて塗り重ねを避ける
  return mesh;
}
