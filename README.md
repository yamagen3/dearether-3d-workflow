# DearEther-Inspired 3D Walking Simulator Video Pipeline

*Dear Esther* のような「幻想的だが落ち着ける」ウォーキングシミュレーター風の3D映像を**動画配信向け**に制作するための、**汎用ワークフローおよびエンジン比較検証プロジェクト**です。

本プロジェクトでは「リッチであれば良い」という前提を置かず、**共通の設計図（Scene Spec / Terrain / Camera Path / Audio System）**を入力として複数の3Dエンジンでプロトタイプを制作し、**画の心地よさ・音響没入感・配信時の動画品質・制作効率**を公平に比較します。

---

## パイロット版コンセプト
- **タイトル**: `01_dawn_cape` — 『払暁の岬と白い灯台』
- **時間帯**: 払暁（夜明け直前、東の空がわずかに白み始める静謐な時間）
- **構成**: 105秒（1分45秒）の凝縮完結構成（導入 → 尾根の歩み → 視界が開ける絶景 → 静かな余韻）
- **比較対象**:
  1. **Three.js**（固定フレームステップによるオフライン高品質レンダリング）
  2. **Unreal Engine 5 軽量版**（M5 MacBook Pro 前提・Movie Render Queue 出力）
- **音響方針**: 環境音（風・草・波）と**地表マテリアル × シューズ別の足音システム**を映像と同格の柱とする（BGMは後段のオプション扱い）。

---

## ディレクトリ構成

`※` の付いたものは容量が大きいため Git に含めていません。[クローン後の再生成](#クローン後の再生成)の手順で作り直します。

```text
.
├── README.md
├── .agents/skills/
│   └── audio-worldfit-audit/      # 音声の世界観適合監査スキル
│       ├── SKILL.md
│       ├── references/ng_checklists.md
│       └── scripts/               # scan_anomalies.py（入口スキャナ）とテスト
├── docs/
│   ├── workflow_architecture.md   # 共通ワークフロー設計・座標系変換・M5 Mac UE5軽量構成
│   ├── comparison_rubric.md       # プロトタイプ比較の評価指標・チェックリスト
│   └── muse_audio_brief.md        # Muse（Opus 5.6）向け sfx-collector 拡張＆収集指示書
├── schemas/
│   ├── scene_spec.schema.json     # 汎用シーン仕様スキーマ
│   ├── terrain_spec.schema.json   # 地形生成仕様スキーマ
│   ├── camera_path.schema.json    # 歩行カメラパス＋着地イベントスキーマ
│   └── audio_system.schema.json   # 環境音レイヤー＋地表×シューズ別足音スキーマ
├── scenes/
│   └── 01_dawn_cape/              # パイロット版『払暁の岬と白い灯台』
│       ├── scene_spec.json        # 4幕構成・払暁ライティング・霧・ランドマーク・音響ゾーン
│       ├── camera_path.json       # 105秒の歩行ルート・左右の足の着地イベント・地表遷移
│       ├── audio_system.json      # 風・波・草の空間ブレンド＋4種地表×leather_boots定義
│       ├── audio_selection.json   # 音声素材の採否・使用区間・試聴記録の台帳
│       ├── audio_pool/            # pool_manifest.json ＋ 48kHz/24bit WAV ※
│       ├── textures/              # texture_sources.json, textures_manifest.json ＋ CC0 PBR 画像 ※
│       ├── terrain/               # terrain_spec.json ＋ ハイトマップ・地表IDマップ PNG ※
│       └── assets/                # ランドマーク .glb ※
├── tools/
│   ├── pipeline_common.py         # 各ツールの共通処理（カメラパス・PNG・スキーマ検証）
│   ├── generate_terrain.py        # 地形 PNG の生成・検証、着地イベントの再計算
│   ├── fetch_pbr_textures.py      # Poly Haven の CC0 PBR を取得しハッシュを記録
│   ├── generate_assets.mjs        # ランドマーク .glb の生成
│   ├── prepare_audio_pool.py      # 台帳に従い原音から作業プールを作成・照合
│   ├── test_prepare_audio_pool.py
│   ├── render_audio.py            # 映像と同期した 48kHz/24bit 音声の書き出し
│   ├── export_ue5_terrain.py      # UE5 Landscape 用の高さ・Weightmap 書き出し
│   └── encode_video.py            # 連番画像＋音声の動画化・配信圧縮テスト
├── prototypes/
│   ├── threejs/                   # Three.js 版（プレビュー・検証・オフライン連番出力）
│   └── ue5_lite/                  # UE5 軽量版（プロジェクト・自動組み立て・テスト。実機では未実行）
└── outputs/                       # 静止画・音声・動画の出力先 ※
```

---

## クローン後の再生成

必要なもの: Python 3.9 以上、Node.js、ネットワーク接続（テクスチャと npm の取得）。リポジトリのルートで、上から順に実行します。

```bash
# 1. 地形（16bit ハイトマップ・地表IDマップ）
python3 tools/generate_terrain.py

# 2. CC0 PBR テクスチャ（Poly Haven・約 190MB）
python3 tools/fetch_pbr_textures.py scenes/01_dawn_cape/textures/texture_sources.json

# 3. ランドマーク .glb
node tools/generate_assets.mjs

# 4. UE5 用の地形と専用アセット
python3 tools/export_ue5_terrain.py
python3 prototypes/ue5_lite/scripts/make_support_assets.py
```

### 音声

原音がなくても、仮音で全編を書き出せます。

```bash
python3 tools/render_audio.py --synth-fallback --out outputs/audio_preview/dawn_cape_synth_48k24b.wav
```

実素材版には、`sfx-collector` で収集した原音フォルダ（`library/originals`）が別途必要です。**原音はこのリポジトリに含まれず、上のコマンドだけでは復元できません。**
`prepare_audio_pool.py` には numpy・scipy・soundfile を入れた Python を使います。

```bash
# 作業プールの作成（--allow-pending-listen は未試聴の素材も暫定で含める。納品時は外す）
python tools/prepare_audio_pool.py --library <library/originals> --allow-pending-listen

# 混入・外れ値の候補を洗い出す（合否は試聴で決める）
SCAN=.agents/skills/audio-worldfit-audit/scripts/scan_anomalies.py
POOL=scenes/01_dawn_cape/audio_pool
python3 $SCAN $POOL/dawn_cape_ambience --profile unmanned_nature --compare-by-slot --propose-clean --json
python3 $SCAN $POOL/dawn_cape_footsteps_boots --profile footstep_outdoor --compare-by-slot --json

# 実素材ミックスの書き出しと、最終音声の監査
python3 tools/render_audio.py --audio-root $POOL --out outputs/audio_preview/dawn_cape_real_48k24b.wav
python3 $SCAN outputs/audio_preview/dawn_cape_real_48k24b.wav --profile master_mix --json
```

### プレビュー

```bash
cd prototypes/threejs
npm ci
npm run dev    # http://localhost:5173
```

詳しくは [Three.js 版](prototypes/threejs/README.md) と [UE5 軽量版](prototypes/ue5_lite/README.md) の README を参照してください。

---

## ワークフローの全体ステップ

1. **設計図定義 (`scenes/<scene_id>/`)**: シーン仕様・地形仕様・歩行パス・音響システムを JSON で定義する。
2. **共通アセット生成**:
   - 16-bit ハイトマップ PNG ＆ 地表マテリアル ID マップ PNG（両エンジン共通）
   - 象徴オブジェクト（灯台・朽ちた小舟・石積み・木道等）の glTF / FBX
   - 音声素材（`sfx-collector` で収集・品質ゲート通過済みの 48kHz / 24bit WAV）
3. **プロトタイプ構築**:
   - `prototypes/threejs/`: 設計図と共通アセットを読み込み、GLSL霧・水面・ポストプロセスでルック構築
   - `prototypes/ue5_lite/`: Python スクリプトで地形・Sequencer カメラ・音響配置を取り込み、軽量設定でルック構築
4. **統一条件での動画書き出し**:
   - 解像度 `1920x1080`（検証用基準） / `30fps`（または `60fps` 統一） / 音声 `48kHz 24bit` → 配信想定エンコード（H.264 / H.265 / YouTube再圧縮耐性確認）
5. **プロトタイプ比較評価**: [comparison_rubric.md](docs/comparison_rubric.md) に基づいて並べて評価する。
