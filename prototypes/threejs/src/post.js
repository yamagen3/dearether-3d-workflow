import { Color, HalfFloatType, NoBlending, ShaderChunk, ShaderMaterial, Vector2, WebGLRenderTarget } from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';

/** HDR(16bit float) → Bloom → ACES → sRGB → フェード → グレイン → TPDF ディザ → 8bit */
export function createPost(renderer, scene3, camera, spec) {
  const composer = new EffectComposer(renderer, new WebGLRenderTarget(4, 4, { type: HalfFloatType, samples: 4 }));
  const bloom = new UnrealBloomPass(new Vector2(4, 4), spec.post.bloom_intensity, 0.72, 0.95), fade = new Color(spec.transitions.color).convertLinearToSRGB();
  const final = new ShaderPass(new ShaderMaterial({
    blending: NoBlending, depthTest: false, depthWrite: false,
    uniforms: { tDiffuse: { value: null }, toneMappingExposure: { value: 2 ** spec.post.exposure_ev }, uFade: { value: 1 }, uFadeColor: { value: [fade.r, fade.g, fade.b] }, uGrain: { value: spec.post.grain_intensity }, uDither: { value: spec.post.dither ? 1 : 0 }, uFrame: { value: 0 } },
    vertexShader: 'varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }',
    fragmentShader: /* glsl */`
      ${ShaderChunk.tonemapping_pars_fragment}
      uniform sampler2D tDiffuse; uniform float uFade, uGrain, uDither; uniform vec3 uFadeColor; uniform uint uFrame;
      varying vec2 vUv;
      // PCG3D: 画素座標とフレーム番号だけで決まる乱数
      vec3 rand(uvec3 v) {
        v = v * 1664525u + 1013904223u; v.x += v.y * v.z; v.y += v.z * v.x; v.z += v.x * v.y; v ^= v >> 16u; v.x += v.y * v.z; v.y += v.z * v.x; v.z += v.x * v.y;
        return vec3(v) / 4294967295.0;
      }
      vec3 toSRGB(vec3 c) { return mix(1.055 * pow(max(c, 0.0), vec3(1.0 / 2.4)) - 0.055, c * 12.92, step(c, vec3(0.0031308))); }
      void main() {
        vec3 c = toSRGB(ACESFilmicToneMapping(texture2D(tDiffuse, vUv).rgb));
        vec2 q = vUv - 0.5;
        c *= 1.0 - 0.16 * smoothstep(0.1, 1.25, dot(q, q) * 2.2); // ごく浅い周辺減光
        c = mix(uFadeColor, c, uFade);
        uvec2 px = uvec2(gl_FragCoord.xy);
        vec3 a = rand(uvec3(px, uFrame)), b = rand(uvec3(px, uFrame + 7919u));
        float luma = dot(c, vec3(0.2126, 0.7152, 0.0722));
        c += (a.x + b.x - 1.0) * uGrain * 0.30 * smoothstep(0.0, 0.12, luma) * (1.0 - 0.6 * luma);   // 輝度のみの微細グレイン
        c += (vec3(a.y + b.y, a.z + b.z, fract(a.x * 7.13) + fract(b.x * 5.37)) - 1.0) / 255.0 * uDither; // 三角分布 ±1LSB
        gl_FragColor = vec4(c, 1.0);
      }`,
  }));
  composer.addPass(new RenderPass(scene3, camera)); composer.addPass(bloom); composer.addPass(final);
  return { composer, set(fadeAmount, frame) { final.uniforms.uFade.value = fadeAmount; final.uniforms.uFrame.value = frame; } };
}
