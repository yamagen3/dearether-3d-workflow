# 共通ワークフロー設計書（Three.js vs UE5 軽量版）

本ドキュメントは、**「自動化のしやすさのためにクオリティを犠牲にしない」**かつ**「MacBook Pro (M5) 上で Three.js と UE5 軽量版を公平に比較する」**ための技術設計仕様です。

---

## 1. 共通化するデータと、個別比較するレイヤー

### 共通化する入力（Engine-Agnostic Assets）
両エンジンは必ず以下の同一ファイル群からシーンを組み立てます。

1. **シーン仕様 (`scene_spec.json`)**: 時間帯・色パレット・霧の設計意図・4幕の展開・配置物座標
2. **地形ハイトマップ (`heightmap_16bit.png`)**: 16-bit グレースケール PNG（例: `1025x1025`、UE5 Landscape の標準サイズに合わせる）
3. **地表マテリアルIDマップ (`surface_map.png`)**: 地形と同じ UV にマッピングされる 8-bit インデックス画像（RGB/R値で地表材質を厳密指定）
   - `0`: Water / Seafloor（水面下）
   - `1`: `wet_rock`（濡れた岩肌）
   - `2`: `damp_grass_soil`（朝露で湿った草土）
   - `3`: `wet_gravel`（濡れた砂利・小石）
   - `4`: `weathered_wood`（朽ちた木道・桟橋）
4. **歩行カメラパス (`camera_path.json`)**: タイムスタンプ別の位置・注視点・歩行リズム（歩幅・着地イベント）・視野角
5. **象徴アセット (glTF 2.0 / FBX)**: 灯台・朽ちた小舟・石積み（ケルン）・ランタン/紙の舟・木道パーツ
6. **共通 CC0 PBR テクスチャ群 (`scenes/<scene_id>/textures/` + `textures_manifest.json`)**:
   - **Poly Haven / AmbientCG（完全 CC0）** から自動取得するシームレス PBR マップ群（`albedo` / `normal_gl` / `roughness` / `ao` / 任意 `displacement`、標準 `2K`・軽量確認 `1K`）。
   - Three.js と UE5 の両方で同じ CC0 テクスチャを適用でき、ライセンス・取得元URL・SHA-256 を `textures_manifest.json` に記録する（`sfx-collector` の `manifest.jsonl` と同じ証跡思想）。
7. **共通音響タイムライン & オーディオ素材**:
   - **重要**: 比較を公平にするため、まずは**共通の音響レンダラー（Python/DSP または 共通WAVミックス）でカメラパス＋地表マップ＋空間ゾーンから完全同期したマスター音声（48kHz/24bit）を合成できる仕組み**と、各エンジン内リアルタイム再生（Web Audio / MetaSounds）の両対応を視野に入れる。
   - 動画配信用の最終比較では、同じ設計ロジックから生成された高品質マスター音声を使うことで、画質・空気感・歩行同期の一体感をブレなく比較できる。

### エンジン別に本領を発揮させるレイヤー（比較対象）
- **空と大気**: Three.js（カスタム大気シェーダー＋グラデーションスカイドーム） vs UE5（Sky Atmosphere + Volumetric Cloud 軽め設定）
- **霧（払暁の主役）**: Three.js（高さ依存＋距離依存のカスタムフォグ＋光散乱近似） vs UE5（Exponential Height Fog + Volumetric Fog）
- **水面**: Three.js（平面反射 / カスタム波シェーダー＋フレネル反射） vs UE5（Water プラグインまたは軽量カスタムマテリアル＋Planar Reflection / SSR）
- **ライティングと暗部階調**: Three.js（Hemisphere + Directional + PointLight + ACESFilmic + Bloom + 微細ディザー） vs UE5（Lumen軽量設定 / Skylight + Directional + PointLight + PostProcessVolume）
- **植生・揺れ**: Three.js（InstancedMesh 草＋頂点シェーダー風揺れ） vs UE5（軽量 Foliage ツール / WPO 風揺れ）

---

## 2. 正規座標系（Canonical Coordinate System）と変換ルール

Three.js と UE5 は軸と単位が異なるため、すべての JSON 仕様書では以下の **正規座標系** を採用します。

- **単位**: メートル (`m`)
- **軸**: 右手系・Y-up
  - `+X`: 東（払暁の薄明が差す方向）
  - `+Y`: 上（標高）
  - `-Z`: 北（岬の先端・海が開ける方向）
  - `+Z`: 南（スタート地点側）
- **地形原点**: 地形メッシュの中心を `(0, 0, 0)` とし、海面高を `Y = 0.0 m` に固定。

### エンジン別変換式
- **Three.js**: 正規座標系をそのまま使用 (`x_three = X`, `y_three = Y`, `z_three = Z`)。
- **UE5 (cm / 左手系 / Z-up)**:
  - `X_ue = X * 100.0`（東方向）
  - `Y_ue = Z * 100.0`（南方向、左手系への整合）
  - `Z_ue = Y * 100.0`（標高）
  - カメラ注視点は座標変換後に `LookAt` 回転を算出するため、ジンバルロックや軸解釈のズレが起きない。

---

## 3. M5 MacBook Pro 向け「UE5 軽量版」構成ガイド

動画配信向け（オフライン書き出し＝Movie Render Queue）を前提としつつ、M5 MBP の Apple Silicon / Metal 環境でストレスなく反復調整できる軽量構成を定義します。

### 採用する設定（軽くて美しい *Dear Esther* 向けプリセット）
- **レンダリング基盤**:
  - リアルタイムの無理な高負荷を避け、**Movie Render Queue (MRQ)** で `Spatial Sample Count: 1`, `Temporal Sample Count: 4〜8`（アンチエイリアス＋霧のノイズ低減）を基本とする。
  - **Lumen**: Software Ray Tracing（詳細トレースは軽量設定、または払暁の低照度に合わせて SkyLight + 控えめな Lumen GI）。重ければ **SSGI / ベイク＋動的ディレクショナル/ポイントライト** へ即切り替え可能な構成にする。
  - **Nanite**: 地形・岩・主要建築は必要に応じてON、ただし**細かい草（アルファマスク多用）は Nanite をオフ**にして従来の軽量LOD＋風揺れマテリアルにする（Mac でのアルファオーバードロー回避）。
- **霧と光の設計**:
  - `ExponentialHeightFog` を主軸とし、`Volumetric Fog` はグリッド解像度を標準〜軽めに留めて灯台・ランタン周囲の光の滲みだけ綺麗に拾う。
  - 払暁は暗部が多くバンディングが出やすいため、PostProcessVolume で **微細なフィルムグレイン（ごく弱い）** と **Tone Curve（ACES）** を設定する。
- **外部依存の排除**:
  - Windows専用プラグインやサードパーティ製マーケットプレイス依存を避け、**UE5 標準機能 + Python Editor Script Plugin** のみで組む。

---

## 4. Three.js の「クオリティ妥協なし」オフライン動画化設計

Three.js 側がリアルタイム画面録画で品質低下・フレーム落ちしないよう、UE5 の MRQ と同等の**固定フレームステップ出力**を採用します。

1. **決定論的タイムステップ**: `renderFrame(frameIndex, fps)` 関数を公開し、カメラ・ヘッドボブ・波・草・灯台回転・霧ノイズのすべてを `t = frameIndex / fps` から決定論的に計算する。
2. **高品質ポストプロセス**:
   - HalfFloat レンダーターゲット（16-bit浮動小数点）で HDR レンダリング（払暁の空・霧のバンディング防止が最優先）
   - `ACESFilmicToneMapping` + 控えめな `UnrealBloomPass`（灯台・ランタンの光暈）+ カスタムディザリング/微細グレインシェーダー
3. **ヘッドレス連番書き出し**:
   - Playwright / Puppeteer（あるいはローカルブラウザのWebCodecs/フレーム保存）で1フレームずつ PNG 連番を書き出し、FFmpeg で動画化＋マスター音声（48kHz/24bit）を合成する。

---

## 5. 共通動画出力・配信圧縮テスト仕様

両プロトタイプから以下の**完全に同一の条件**で動画ファイルを書き出します。

| 項目 | マスター出力（比較基準） | 配信想定テスト出力（YouTube想定） |
| :--- | :--- | :--- |
| 解像度 | `1920 x 1080`（将来4K拡張可） | `1920 x 1080` |
| フレームレート | `30 fps`（映画的・落ち着き重視） | `30 fps` |
| 尺 | `105 秒`（3,150 フレーム） | `105 秒` |
| 映像コーデック | ProRes 422 / H.264 CRF 14 (10-bit推奨) | H.264 High / 8〜12 Mbps（暗部・霧の破綻チェック用） |
| 音声 | 48kHz / 24bit PCM (WAV) | AAC 320kbps / 48kHz |
| ラウドネス目標 | `-16 LUFS` 付近（静謐なので `-18〜-16 LUFS` 許容、True Peak <= `-1.5 dBTP`） | 同左 |
