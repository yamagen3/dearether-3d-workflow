# UE5 軽量版『払暁の岬と白い灯台』

共通データ（`scenes/01_dawn_cape/`）から UE5 のレベル・カメラ・霧・書き出し設定を組み立てます。
Poly Haven の CC0 2K PBR 6 材質、海面の波、朝露の草も自動で構築します。
**このマシンには UE5 が未導入のため、実機では未実行です。** 計算とスクリプトの流れはモックで検証済み、API 名は UE 5.8 の公式ドキュメントと照合済みですが、光量などの見た目は実機での調整が前提です。

| 場所 | 内容 |
| :--- | :--- |
| `DawnCapeLite/` | プラグインと描画設定を済ませた空プロジェクト（UE 5.8 用） |
| `import_assets/` | 1009x1009 の 16bit 高さ、8bit Weightmap 4枚、取り込み値（`tools/export_ue5_terrain.py` で再生成） |
| `import_assets/` の `water_*.png`、`grass_tuft.glb` | UE 版専用の波の法線・浅瀬マスク・草の株（`scripts/make_support_assets.py` で再生成） |
| `scripts/import_dawn_cape.py` | 自動組み立てスクリプト |
| `tests/` | UE なしで動くテスト |

## 1. UE5 を最小構成で入れる（M5 MacBook Pro）

1. **Xcode を確認**: `xcodebuild -version`。UE 5.8 は Xcode 26.0 以上が必要で 26.1.1 が推奨、**26.4 は非対応**です（確認時点のこのマシンは 26.2）。App Store の自動更新で 26.4 に上がらないよう注意してください。一度 Xcode を起動して追加コンポーネントも入れます。
2. Epic Games Launcher → Unreal Engine → ライブラリ → `+` で **5.8** を選びます。
3. インストール前に **オプション** を開き、次を外します。実際の容量はその画面に表示されます。
   - 対象プラットフォーム: Android / iOS / tvOS / Linux など **Mac 以外すべて**
   - Starter Content、Templates and Feature Packs
   - Engine Source、Editor symbols for debugging
4. メモリは Epic の推奨が 32GB 以上、最小が 16GB です（このマシンは 24GB）。書き出し中は他の重いアプリを閉じてください。

## 2. プロジェクトを開く

`DawnCapeLite/DawnCapeLite.uproject` を開きます。初回はシェーダーのコンパイルを待ちます。
次のプラグインは有効化済みです。自分で作ったプロジェクトを使う場合は Edit > Plugins で有効にして再起動します。

- Python Editor Script Plugin / Editor Scripting Utilities / Sequencer Scripting / Movie Render Queue

## 3. 組み立て（スクリプト2回 + 手作業1回）

UE の Python API には、PNG から Landscape を**新規作成**する関数がありません。そこだけ手作業です。

1. Output Log の入力欄を `Cmd` にして実行します。

   ```
   py "<リポジトリ>/prototypes/ue5_lite/scripts/import_dawn_cape.py"
   ```

   初回は 2K テクスチャ 30 枚の取り込みとシェーダーのコンパイルを待ちます。Landscape 以外がすべて作られ、ログに取り込み用の値とファイルの絶対パスが出ます。
2. Landscape モード（Shift+2）→ Manage → New → **Import from File** で次のように設定します。

   | 項目 | 値 |
   | :--- | :--- |
   | Heightmap File | `import_assets/heightmap_ue5_1009_16bit.png` |
   | Material | `/Game/DawnCape/Materials/M_DawnCape_Landscape` |
   | Section Size / Sections Per Component / Components | 63x63 / 2x2 / 8x8（全体 1009x1009） |
   | Layers | Create Layer Info（Weight-Blended）の後、同名の `weight_*.png` を4つ指定 |

   Location と Scale は既定のままで構いません。次の実行で `(-12000, -12000, 1500)` と `(23.8095, 23.8095, 8.203125)` に設定されます。
3. 同じ `py` コマンドを**もう一度**実行します。Landscape は残り、自動生成分（タグ `DawnCapeAuto`）だけ作り直されます。

最後のログが `警告 0 件` になれば完了です。設定できなかった項目があれば、プロパティ名つきで警告に残ります。

> 自動生成したアクターとシーケンスへの手直しは再実行で消えます。調整は `scripts/import_dawn_cape.py` の `LOOK`（配色は `TERRAIN_GRADE` と `LANDMARK_GRADE`）に書いてください。
> `M_DawnCape_*` の材質は、アセットを残したままノードだけを毎回作り直します。Landscape の参照は切れませんが、ノードへの手直しは消えます。
> テクスチャは、元ファイルと設定が変わったものだけを取り込み直します。

### 作られるもの

- カメラ: 3150 フレームすべてに 1 キーずつ（Linear）。補間は UE に任せず、Three.js 版と同じ式の値を焼き込みます
- 霧: 視程カーブ `fog_visibility_m` を UE の `FogDensity` に換算して同じく 3150 キー
- 灯台・小舟・石積み・木道の踏板・入江の灯り（明滅と揺れも焼き込み）
- CC0 PBR テクスチャ、地形・ランドマーク・海面・草の材質（次の表）
- SkyAtmosphere、Height Fog、Lumen（ソフトウェア）、ACES、控えめな Bloom とグレイン

| 対象 | 自動で構築される内容 |
| :--- | :--- |
| テクスチャ `/Game/DawnCape/Textures/<材質ID>/` | `textures_manifest.json` の 6 材質 × 5 枚。albedo だけ sRGB。`normal_gl` は OpenGL 規約なので `flip_green_channel` を有効化 |
| `M_DawnCape_Landscape` | 4 レイヤーの Albedo / Normal / Roughness / AO。`tiling_m` の実寸で貼り、急斜面（約 31〜47 度）は側面から投影した岩へ切り替え |
| `M_DawnCape_weathered_wood` / `_lighthouse_plaster` / `_cairn_stone` | `.glb` の同名スロットへ割り当て。扉や金具などほかのスロットは `.glb` の材質のまま |
| `M_DawnCape_Water` | 2 方向の法線スクロール、水深による深浅色、フレネル。波高・波長・向き・速さ・色・粗さは `scene_spec.json` の `water` に従う |
| `M_DawnCape_Grass` と `DawnCape_Grass` | 歩行路から 14m 以内の草地に最大 12,000 株（1 株 70 三角形）。1 つの HierarchicalInstancedStaticMesh で、`SimpleGrassWind` で揺れる |

草が重い、または不要な場合は `--no-grass` を付けて実行します。株数は `LOOK["grass_max"]` で変えられます。

### 最初に見て調整する点（`LOOK`）

仕様書は光の**比率**だけを決めています。空の明るさ（`twilight_sun_lux`）、霧の色の強さ（`fog_luminance`）、灯りの光度（`candela_per_unit`）は仮の初期値です。

Three.js 版と比べるときは、次の違いが残っていることを前提にしてください。

- 波は法線だけで、海面の形は動きません。岸の泡と、海底が透ける表現はありません
- 地形には苔・水たまり・踏み跡・層理・ノイズによる色むらがなく、変位マップは取り込むだけで使っていません
- 草の揺れる向きは `SimpleGrassWind` 任せで、`wind.direction_deg` は反映されません。株数と配置も Three.js 版とは異なります
- 木道の踏板は全枚が同じ木目です

## 4. Movie Render Queue で書き出す

Window > Cinematics > Movie Render Queue に `DawnCape` が登録済みです。**Render (Local)** を押すか、次を実行します。

```
py "<リポジトリ>/prototypes/ue5_lite/scripts/import_dawn_cape.py" --render
```

1920x1080 / 30fps / Spatial 1 / Temporal 8（`--temporal 4` で軽量化）。出力先は `outputs/ue5_lite/exr/` です。

**既定は EXR です。** 当初案の「16bit PNG」と「ProRes 直接出力」は Mac の MRQ では使えません。

- PNG は 8bit 固定です。払暁の暗部では縞が出やすいため `--format png` は確認専用です
- ProRes 出力は Epic の資料で Windows 専用とされています（`--format prores` を指定しても、出力機能がなければ EXR に切り替わります）

## 5. マスター音声と合成する

ffmpeg が必要です（このマシンは未導入。`brew install ffmpeg`）。以下のコマンドは未実行です。

```bash
cd <リポジトリ>
python3 tools/render_audio.py --synth-fallback     # 実素材が揃ったら --audio-root <library/originals>

# 比較用マスター: ProRes 422 HQ 10bit + 24bit PCM
ffmpeg -framerate 30 -start_number 0 -apply_trc iec61966_2_1 -i outputs/ue5_lite/exr/dawn_cape.%04d.exr \
  -i outputs/audio_preview/dawn_cape_synth_48k24b.wav \
  -vf "scale=out_color_matrix=bt709:out_range=tv,format=yuv422p10le,fade=t=in:st=0:d=2.5:color=0x05070b,fade=t=out:st=100:d=5:color=0x05070b" \
  -c:v prores_ks -profile:v 3 -color_primaries bt709 -color_trc bt709 -colorspace bt709 \
  -c:a pcm_s24le -t 105 outputs/ue5_lite/dawn_cape_ue5_master.mov

# 配信想定（暗部・霧の破綻チェック用）
ffmpeg -i outputs/ue5_lite/dawn_cape_ue5_master.mov -c:v libx264 -profile:v high -pix_fmt yuv420p \
  -b:v 10M -maxrate 12M -bufsize 20M -c:a aac -b:a 320k -movflags +faststart outputs/ue5_lite/dawn_cape_ue5_youtube.mp4
```

- 連番は `0000` から `3149` の 3150 枚です。足りなければ音声とずれるため、合成前に枚数を確認します
- 冒頭と末尾の暗転は ffmpeg 側で掛けます（直線。Three.js 版は smoothstep なので、途中の濃さがわずかに違います）

## 6. UE なしでの確認

```bash
python3 tools/export_ue5_terrain.py --verify
python3 prototypes/ue5_lite/tests/test_import_dawn_cape.py    # 32 件
python3 prototypes/ue5_lite/scripts/import_dawn_cape.py    # 換算値と、テクスチャ・草の数の要約
```

テストはモックの上で動きます。ノードの配線・ピン名・プロパティ名・数値は確認できますが、シェーダーのコンパイルと見た目は実機でしか確認できません。
ノードのピン名と `SimpleGrassWind` の場所は公式 API ドキュメントに記載がなく、未照合です。実機で合わなければ、接続できなかったピンと候補名が警告に出ます。

## 参照

- [LandscapeProxy（Python API）](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/LandscapeProxy)
- [macOS の要件](https://dev.epicgames.com/documentation/en-us/unreal-engine/macos-development-requirements-for-unreal-engine)
- [書き出し形式](https://dev.epicgames.com/documentation/en-us/unreal-engine/cinematic-rendering-export-formats-in-unreal-engine) / [Movie Render Graph ノード（ProRes の対応 OS）](https://dev.epicgames.com/documentation/en-us/unreal-engine/movie-render-graph-nodes-in-unreal-engine)
