# Muse（Opus 5.6）向け：音声素材収集・`sfx-collector` 拡張指示書

本ドキュメントは、[/Users/mr.k/Downloads/素材集](/Users/mr.k/Downloads/素材集) にある `sfx-collector` を拡張し、パイロット版**『払暁の岬と白い灯台 (`01_dawn_cape`)』**用の高音質音声素材を収集するための設計案・編集指示書です。

> **設計方針（最優先事項）**
> - **BGMは二の次**とし、まずは **「払暁の環境音（風・草・波・潮）」** と **「地表4種 × 革ブーツの足音」** に集中する。
> - 48kHz / 24bit 以上のクリアな CC0 音源（Freesound / Wikimedia 主軸）を優先する。
> - 原音 (`library/originals/`) は不変管理とし、用途別の調整はレシピ側で行う既存ルールを維持する。

---

## 1. 収集対象の内訳（合計2テーマ構成）

既存の `meadow_stage` / `ocean_calm_stage` の知見を活かしつつ、本シーン専用に以下の2テーマを追加します。

### テーマA：`dawn_cape_ambience`（払暁の岬：環境音＋空間アクセント）
シーンの移動（狭い岩道 → 朝露の尾根 → 開けた岬）に合わせて空間ブレンドするための5スロット。

| スロット | 役割（映像との対応） | プロファイル | 目標本数 | 尺の目安 |
| :--- | :--- | :--- | :---: | :--- |
| `01_dawn_coastal_wind` | 全編の土台。払暁の冷たく静かな海風（突風・マイク吹かれ厳禁） | `relaxation` | 4 | 20〜180秒 |
| `02_ridge_grass_breeze` | Act 2（尾根）。朝露を帯びた草が風にそよぐ音 | `relaxation` | 4 | 15〜120秒 |
| `03_distant_calm_waves` | Act 3〜4（岬が開ける）。崖下の穏やかな波と潮騒 | `relaxation` | 4 | 20〜180秒 |
| `04_cove_water_lapping` | Act 3〜4（入江の近景）。岩場や浅瀬を静かに洗う潮の音 | `relaxation` | 3 | 15〜120秒 |
| `05_wood_boat_creak` | 点音源（任意アクセント）。朽ちた小舟・木道が風で微かに軋む音 | `oneshot` | 3 | 1.0〜8.0秒 |

### テーマB：`dawn_cape_footsteps_boots`（地表4種 × 革ブーツ足音）
地表マテリアル ID（`1〜4`）に1対1で対応する足音素材。
**重要なポイント**：Freesound の 48kHz/24bit 高音質足音は「単発1歩」だけでなく「数秒〜十数秒の連続歩行録音」が多いため、**単発・連続の両方を拾える尺 `[0.4, 25.0]`** にして収集し、連続録音の場合は後段で1歩ずつ切り出せるようにします。

| スロット | 地表マテリアルID | 対象イメージ（革ブーツ／硬めソール） | プロファイル | 目標本数 |
| :--- | :---: | :--- | :--- | :---: |
| `01_wet_rock_boots` | `1: wet_rock` | 濡れた岩肌・石畳を踏む硬質でわずかに湿ったブーツ音 | `footstep` (または緩和 `oneshot`) | 6 |
| `02_damp_grass_boots` | `2: damp_grass_soil` | 朝露で湿った草・土を踏む柔らかく鈍いブーツ音 | `footstep` | 6 |
| `03_wet_gravel_boots` | `3: wet_gravel` | 濡れた小石・砂利を踏む粒立ちのあるブーツ音 | `footstep` | 6 |
| `04_weathered_wood_boots` | `4: weathered_wood` | 潮風で朽ちた木道・古い板を踏む低い響きと微かな軋み | `footstep` | 6 |

---

## 2. `sfx-collector` への小規模改修指示（Opus 5.6 向け）

現在の `themes.yaml` にある `oneshot_min_snr_db: 32.0` はスタジオ録音の単発SE向けであり、**屋外録音のリアルな足音（微かな空気感や風を含む良質なフォーリー素材）を弾きすぎる恐れ**があります。

以下の最小改修を `/Users/mr.k/Downloads/素材集` に実施してください：

1. **新プロファイル `footstep` の追加 (`config.py` / `dsp.py` / `themes.yaml`)**
   - `quality_defaults` に以下を追加：
     - `footstep_min_snr_db: 18.0`（屋外フォーリー足音でもクリアな素材を通す。ハム・クリッピング・偽ハイレゾ検査は従来通り厳格に維持）
     - `footstep_min_peak_dbfs: -36.0`（湿った草・土の足音はピークが低めなため）
   - `dsp.py` のプロファイル分岐で `profile == "footstep"` をサポート（`oneshot` と同じくトランジェント許容・クレスト制限なし、SNRとピーク下限のみ `footstep_*` を使用）。
   - 既存テスト（`tests/`）が壊れないこと、および `footstep` プロファイルの単体テストを追加してパスさせること。
2. **`themes.yaml` へ下記2テーマを追記**（既存の3ステージはそのまま維持）。

---

## 3. `themes.yaml` 追記用 YAML 案

```yaml
  # 払暁の岬：環境音レイヤー（風・草・穏やかな波・入江の潮・微かな木の軋み）
  dawn_cape_ambience:
    description: "払暁の岬と白い灯台：静謐な海風・朝露の草・崖下の穏やかな波・入江の潮・古い木の軋み"
    max_per_author: 2
    slots:
      01_dawn_coastal_wind:
        target_count: 4
        queries:
          - "gentle coastal wind"
          - "calm sea breeze"
          - "soft cold wind field"
          - "quiet night wind"
        exclude:
          - "storm"
          - "howling"
          - "gust"
          - "hurricane"
          - "thunder"
          - "mic"
          - "microphone"
          - "traffic"
          - "car"
          - "airplane"
          - "voice"
          - "talking"
          - "music"
          - "dog"
          - "siren"
        duration_sec: [20.0, 180.0]
        profile: "relaxation"

      02_ridge_grass_breeze:
        target_count: 4
        queries:
          - "wind through grass"
          - "soft grass rustling"
          - "meadow breeze calm"
        exclude:
          - "footsteps"
          - "walking"
          - "running"
          - "mower"
          - "storm"
          - "traffic"
          - "voice"
          - "music"
          - "insects"
          - "cicada"
        duration_sec: [15.0, 120.0]
        profile: "relaxation"

      03_distant_calm_waves:
        target_count: 4
        queries:
          - "distant ocean waves calm"
          - "gentle sea waves shore"
          - "quiet ocean swell"
        exclude:
          - "storm"
          - "crash"
          - "thunder"
          - "crowd"
          - "people"
          - "boat"
          - "engine"
          - "voice"
          - "music"
          - "seagull"
        duration_sec: [20.0, 180.0]
        profile: "relaxation"

      04_cove_water_lapping:
        target_count: 3
        queries:
          - "gentle water lapping rocks"
          - "soft sea water lapping"
          - "calm tide shore"
        exclude:
          - "splash"
          - "dive"
          - "storm"
          - "pool"
          - "voice"
          - "traffic"
          - "music"
        duration_sec: [15.0, 120.0]
        profile: "relaxation"

      05_wood_boat_creak:
        target_count: 3
        queries:
          - "old wooden boat creak"
          - "wood creaking gentle"
          - "wooden dock creak"
        exclude:
          - "door slam"
          - "horror"
          - "scream"
          - "engine"
          - "voice"
          - "music"
        duration_sec: [1.0, 12.0]
        profile: "footstep"

  # 払暁の岬：地表4種 × 革ブーツ足音（単発または切り出し用の連続歩行録音）
  dawn_cape_footsteps_boots:
    description: "払暁の岬の歩行用：革ブーツ/トレッキングブーツ × 濡れた岩・湿った草土・濡れた砂利・朽ちた木道"
    max_per_author: 2
    slots:
      01_wet_rock_boots:
        target_count: 6
        queries:
          - "footsteps boots stone"
          - "walking boots rock wet"
          - "heavy boots stone footsteps"
          - "footsteps wet pavement boots"
        exclude:
          - "running"
          - "sprint"
          - "heels"
          - "high heels"
          - "crowd"
          - "traffic"
          - "voice"
          - "talking"
          - "music"
        duration_sec: [0.4, 25.0]
        profile: "footstep"

      02_damp_grass_boots:
        target_count: 6
        queries:
          - "footsteps wet grass boots"
          - "walking damp grass dirt"
          - "footsteps soil grass slow"
          - "boots walking mud grass"
        exclude:
          - "running"
          - "sprint"
          - "crowd"
          - "dog"
          - "voice"
          - "talking"
          - "music"
        duration_sec: [0.4, 25.0]
        profile: "footstep"

      03_wet_gravel_boots:
        target_count: 6
        queries:
          - "footsteps wet gravel boots"
          - "walking gravel slow boots"
          - "boots on pebbles footsteps"
        exclude:
          - "running"
          - "sprint"
          - "car"
          - "traffic"
          - "crowd"
          - "voice"
          - "talking"
          - "music"
        duration_sec: [0.4, 25.0]
        profile: "footstep"

      04_weathered_wood_boots:
        target_count: 6
        queries:
          - "footsteps wooden boardwalk boots"
          - "walking old wood planks boots"
          - "boots wooden bridge creak"
          - "footsteps wooden dock"
        exclude:
          - "running"
          - "heels"
          - "stairs"
          - "indoor"
          - "crowd"
          - "voice"
          - "talking"
          - "music"
        duration_sec: [0.4, 25.0]
        profile: "footstep"
```

---

## 4. 収集後に欲しいレポート（Muse / Opus 5.6 からの返却物）

収集実行後、以下をまとめて返してもらえると、そのまま Three.js / UE5 共通音響システムへ組み込めます：
1. 各スロットの取得件数と採用ファイル一覧（`manifest.jsonl` 準拠のパス・ライセンス・サンプルレート・長さ）
2. 足音スロットについて、**単発（1歩）か連続歩行録音か**の判別メモ（連続録音の場合は、後段のスライサーで1歩ずつ切り出す対象としてマーク）
3. もし特定スロット（特に `01_wet_rock_boots` や `04_weathered_wood_boots`）が 48kHz/24bit + CC0 で不足した場合は、クエリ調整案または代替候補リスト
