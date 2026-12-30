# 払暁の岬と白い灯台 — Three.js 版

`scenes/01_dawn_cape/` の共通データをそのまま読み、時刻 `t` だけから1フレームを描きます。

```bash
npm install
npm run dev       # プレビュー http://localhost:5173
npm run build     # dist/ に書き出し（共通データも同梱）→ npm run preview
npm run verify    # .glb・カメラ（Python と照合）・二足接地・音声同期・描画の検証
npm run stills    # 主要4幕の静止画 → outputs/threejs_stills/
npm run assets    # 共通 .glb の再生成（tools/generate_assets.mjs）
```

操作: `Space` 再生 / `1`–`4` 幕 / `←` `→` 1秒（Shift で5秒）/ `M` 音あり / 音無し / `H` 表示を消す。
`/viewer.html?asset=lighthouse&az=30&el=15` で `.glb` を単体確認できます。

## 音声

効果音は常にある前提で、最初から「音あり」です。ボタンか `M` で「音無し」にできます（音量だけを変え、音源は止めません）。

`outputs/audio_preview/` の次のファイルを上から順に探します。どちらも読めなければ、その旨を出して映像だけで再生します。

1. `dawn_cape_real_48k24b.wav`
2. `dawn_cape_synth_48k24b.wav`（開発用に `?audio=synth` で優先）

描画の準備と並行して音声を丸ごと `AudioBuffer` へ展開します（`src/audio.js`。`decodeAudioData` が 24bit WAV を読めないブラウザでは `src/wav.js`）。
再生中の映像時刻は毎フレーム `開始位置 + (AudioContext.currentTime − 開始時刻)` で求めます。シークと幕の移動では音源を作り直します。
連番書き出し（`?offline=1`）では音声を読みません。

## 二足接地

`CameraPath.bipedalState(t)`（`src/core/cameraPath.js`）が、`camera_path.json` の着地イベントから左右の足の状態を返します。軸足は接地点に固定し、振り出し足だけが次の着地点へ動きます。`position` だけの旧形式のイベントも読めます。

- `getState()` の `surfaceId` / `surface` は、時間区間ではなく直前に着地した足の接地面です。`leftFoot` / `rightFoot` / `pivotFoot` / `swingFoot` / `nextLanding` / `activeStep` も返します。
- 画面の「地表」は、足音を鳴らした足とその接地面です（`L 濡れた岩`、`R 木道`）。
- 地形の材質境界は、歩行路から 1.1m 以内では `surface_map.png` のとおりに描き、3m より外でだけノイズで揺らします。
- 踏板の配置と木道の範囲は `src/world/boardwalk.js` が同じ寸法から求めます。

## CC0 PBR テクスチャ

`scenes/<scene>/textures/textures_manifest.json` を `src/world/pbr.js` が読み、材質 ID で結び付けます（dev / build / 静的配信とも `scene/textures/` から配信）。

- 地形: `wet_rock`（三平面投影）/ `damp_grass_soil` / `wet_gravel`。5マップを2枚に詰めて GPU へ渡します。割り当ては `src/stage.js` の `TERRAIN_MATERIALS`。
- ランドマーク: `.glb` の材質名が ID と一致すれば差し替えます。`TEXCOORD_0` は 1.0 = `tiling_m` メートルなので、UE5 でも同名の材質へそのまま貼れます。
- 色調: albedo を平均色で割り、模様だけを払暁の配色に重ねます。ランドマークの調整は `src/world/landmarks.js` の `GRADE`。
- マニフェストや画像が無ければ、手続きテクスチャ（`.glb` は内包 PNG）で描きます。`?pbr=0` で比較できます。

## 動画の書き出し

```bash
npm run render                          # 3150 枚 → outputs/threejs_frames/（中断しても続きから）
npm run render -- --start-frame 2100 --end-frame 2189 --out-dir /tmp/clip   # 70〜73 秒だけの確認

# 動画化（リポジトリ直下で。--dry-run で連番の欠けとコマンドだけ確認）
python3 tools/encode_video.py --source-type threejs --dry-run
python3 tools/encode_video.py --source-type threejs --frames-dir /tmp/clip --start-frame 2100 --end-frame 2189 --out-dir /tmp --prefix clip
```

範囲は両端を含み、別プロセスで分担もできます。既存の PNG は寸法と末尾を調べ、壊れていれば描き直します。最後に範囲内の欠けを確認します。
動画化には ffmpeg が必要です（`brew install ffmpeg`）。ProRes のマスターと YouTube 想定の H.264 を作ります。

主なオプション: `--ss 1.5`（スーパーサンプリング）`--width --height --fps`。シーンの見た目を変えたら `--force` で描き直してください（付けないと正常な既存ファイルは飛ばします）。`--from --to --out` は範囲と出力先の短縮名です。Chrome が標準の場所に無いときは `CHROME_PATH` を指定します。

## 自動化 API

`window.__DAWN_CAPE__`: `setTime(sec)` / `renderFrame(frameIndex, fps = 30)` / `getState()` / `captureFrame(frameIndex, fps)`（PNG data URL）。
URL: `?offline=1&w=1920&h=1080&ss=2&terrain=1024&grass=1.4`（UI なし）、`?t=72`（開始時刻）、`?terrain=256`・`?dpr=1`（軽量化）。

## 仕様との関係

- 空・霧・海の色は、ACES 後に `scene_spec.json` の sRGB 値へ戻るよう逆変換して使います（`src/core/color.js`）。
- 霧は `3.912 / visibility_m` を密度とする指数高さ霧。全マテリアルが `src/glsl/atmosphere.js` の同じ関数を通ります。
- 視程の約1.7倍より遠い灯りは伏せています。物理的には灯だけ霧を透けますが、Act 2 で灯台を隠す仕様を優先しました。
- 急斜面の岩肌にだけ、見た目用の凹凸（最大 0.35m）を足しています。歩行面とランドマークの足元はハイトマップのままです。歩行路から約 2〜20m の岩壁は格子を約 6cm に細分し、縦の段差を防ぎます（`?walls=0` で比較）。
