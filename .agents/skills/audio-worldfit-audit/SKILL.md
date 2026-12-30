---
name: audio-worldfit-audit
description: Audits, ranks, and cleans audio (ambience, sound effects, footsteps, final mixes) so it fits the scene setting. Finds voices or children in an unmanned place, wrong time of day, indoor reverb outdoors, wrong ground or footwear, dropouts, and level jumps. Compares candidates of the same slot for outliers and proposes clean segments to extract before mixing. Use for audio audit, sound selection, clean extraction, or final master checks in 3D environment videos, games, and video production. 音選び、素材収集、候補の比較、外れ値検知、人声混入の確認、純粋音抽出、きれいな区間の切り出し、音の違和感の調査、最終音声の監査で使う。
---

# 音声の世界観適合監査

シーン設定と矛盾する音を**音選びの段階で**見つけ、純粋な区間だけを取り出してからミックスする。最終音声の監査は、混入の見落としとミックスの不具合を拾う最後の確認にすぎない。

## 鉄則

1. **数値やメタデータだけで承認しない。** `fs487004`（海辺の風）はタイトル・タグ・DSP 品質ゲートをすべて通過したが、子供の声と会話が入っていた。
2. **スキャナの `proposed` は承認ではない。** 検知した区間を除いた残りにすぎず、見逃した異音が入りうる。
3. **原音は削除・上書き・移動しない。** 除外も切り出しも作業プール側で行う。

## 手順

### 1. シーン設定と「目的の音」を決める

時間帯／無人か有人か／屋内か屋外か／天候／地表／履物を書き出す。次に、スロットごとに目的の音を 1 文で決める（例：`01_dawn_coastal_wind` は「夜明けの無人海岸の、途切れない風と遠い波」）。鳴ってよい音と、鳴ってはいけない音も書く。不明な項目は推測で埋めず、依頼者に確認する。

### 2. 入口選別（収集直後・音選び）

このスキルのディレクトリで実行する（Python 3.9+ 標準ライブラリのみ）。

```bash
python3 scripts/scan_anomalies.py --manifest <manifest.jsonl か pool_manifest.json> \
  --profile unmanned_nature --compare-by-slot --propose-clean \
  --min-clean-sec 15 --guard-sec 2 --max-segment-sec 60 --decode-with-afconvert --json
```

比較対象は収集済みの候補に限られる。収集時のフィルタ（ライセンス、DSP 品質ゲートなど）で落ちた候補は含まれないので、`rank` 1 でも「入手できる中で最良」とは限らない。

マニフェストがなければ、ファイルかフォルダを渡す。その場合は親フォルダをスロットとみなす。環境音と足音はプロファイルが違うので、別々に実行する。両方を含む `pool_manifest.json` では、代わりにテーマのフォルダを渡す。

| profile | 対象 | 検知する候補 |
|---|---|---|
| `unmanned_nature` | 環境音の素材 | 声らしい音、低域バースト、突発音 |
| `footstep_outdoor` | 足音の素材 | 声らしい音、2重打ち、長い残響 |
| `master_mix` | 足音込みの最終音声 | 声らしい音、0.18 秒以上の低域バースト、クリック、0.5 秒以上の音切れ（L/R 個別にも検査し、`channel` に出る）、15 dB 以上の急な段差 |

**結果の読み方**

- `status`：`SUSPECT`（候補あり）、`NO_CANDIDATES`（候補なし。合格ではない）、`INVALID`（空・完全無音・壊れたサンプル。使わない）。
- `needs_review: true`：`review_reasons` を必ず確認する。足音の 2 重接地が 25% を超え、個別報告を止めた場合や、片チャンネルが全編無音の場合もここに出る。
- `slots[].candidates`：`rank` は 1 が最良候補。`slot_outliers` に、他の候補と大きく違う特徴と理由が出る。特徴は平均せず、1 つずつ「自分以外の候補」の中央値と比べている。
- `recommended_status`：`KEEP_FOR_LISTENING`／`SUSPECT`／`REJECT`／`INVALID`。試聴の優先順位を決める推奨で、ファイル判定ではない。5 本未満のスロットでは、比較だけで `REJECT` は出ない。3 本未満では外れ値を判定しない。
- `clean_proposals.segments`：すべて `proposed`。秒数は原音の先頭から数える。
- `score` は聴く順番の目安で、確率ではない。

**終了コード**：0 は全ファイルを走査できた（候補や `INVALID` の有無は問わない）。2 は読めないファイルがある。2 のときは `errors` を解消してから選ぶ。FLAC や AIFF などは `--decode-with-afconvert`（macOS）を付けないと `errors` になる。フォルダ内の種類が分からないファイルは `warnings` に出る（終了コードは変わらない）。音声なら変換して走査し直す。

動作確認は `python3 scripts/scan_anomalies.py --self-test`。実素材がない環境では、実素材の項目は `SKIP` になる。

**スキャナの限界**

- 背景より小さい声、ささやき声、短い子音は見逃す。実測では、波音より約 3 dB 以上小さい声を検知できないことがあった。
- 海鳥の鳴き声や木のきしみも `speech_like_activity` に出る。声かどうかは試聴で決める。
- 音切れ以外は左右を混ぜて調べる（ほぼ逆相のファイルは L だけ）。左右で逆相の声などは打ち消し合い、検知できないことがある。
- スロットの全候補に同じ異音があると、比較では外れ値にならない。
- 時間帯・地表・履物の不一致、虫や車などの音の種類は判定しない。
- `master_mix` は、減衰のある突発音（ドアの音など）を足音と区別できないので報告しない。素材の段階で見つける。

### 3. 直接試聴（必須）

エージェント自身が `read_file`（`AudioOptions` で区間を指定）で音声を開いて聴く。環境によってツール名は異なる。

1. 怪しい区間を、前後 2 秒ほど含めて `score` の高い順に聴く。
2. 採用したい候補は、`rank` の順に**全編を通して**聴く。候補が 0 件でも省略しない。
3. [references/ng_checklists.md](references/ng_checklists.md) の該当シーンの表で確認する。
4. 聴こえた音を、秒数と具体的な言葉で記録する（例：「0:27 子供の叫び声」）。

音声を聴けない環境では、スペクトログラムや数値で代用しない。`HOLD`（未試聴）とし、聴ける人かエージェントに渡す。

### 4. ミックス前の純粋音抽出（Clean Extraction）

1. 採否を `audio_selection.json` に書く。混入区間は `masked` に、使う区間は `segments` に `proposed` で入れる。きしみや足音などの単発音は、`--propose-clean` に頼らず、目的音の前後を手動で指定する。形式は[試聴証跡の JSON](references/ng_checklists.md#試聴証跡の-json)。
2. `python tools/prepare_audio_pool.py --preview` で `proposed` の区間を書き出し、最初から最後まで聴く。
3. [切り出しのチェック観点](references/ng_checklists.md#純粋音の切り出し)を満たした区間だけ、証跡を付けて `approved` に変える。
4. `python tools/prepare_audio_pool.py` でプールを作る。原音は変わらず、`approved` の素材と区間だけが書き出される。
5. **切り出し後のファイルを聴き直す。** 端の欠けや残った異音があれば `rejected` に戻し、区間を直す。
6. `python tools/prepare_audio_pool.py --check --strict-audit` で、ハッシュの一致と、台帳に未試聴の `USE_FULL` が残っていないことを確認する。

試聴が終わる前に仮ミックスが必要なときだけ、作成と `--check` の両方に `--allow-pending-listen` を付ける。`pending_listen` の `USE_FULL` が暫定で入り、マニフェストに `provisional_pending_included: true` と件数が残る。`proposed`・`rejected`・`HOLD`・`REJECT` は入らない。暫定プールの音は納品に使わない。

`prepare_audio_pool.py` はプロジェクト側のツール。numpy、scipy、soundfile の入った Python で動かす。ないプロジェクトでは、同じ規則（原音は読むだけ、`approved` だけを書き出す、証跡を残す）を別の手段で守る。

### 5. ミックス

承認済みの作業プールだけを使う（暫定プールは仮ミックス専用）。素材を差し替えたら、その素材を使う音声をすべて再合成する。

### 6. 最終監査

`--profile master_mix` で走査し、全編を聴く。確認するのは次の 5 点だけ。素材の良し悪しを初めて判断する場にしない。

- 混入の残り
- つなぎ目
- 音切れ
- 音量の段差
- 映像との同期

混入が見つかったら、最終音声で消そうとせず手順 2〜4 に戻る。

## 判定

**ファイル判定**（1 ファイルに 1 つ）

| 判定 | 条件 |
|---|---|
| `USE_FULL` | 全編を試聴し、目的の音だけが鳴っている。スキャンの候補もすべて説明できる |
| `USE_SEGMENTS` | 異音が限られた区間だけにある、または一部しか試聴していない。`approved` の区間が目的の音として使える |
| `HOLD` | 未試聴、音源を特定できない、または好みの判断が要る。使わない |
| `REJECT` | 設定と矛盾する音が広く散らばる、切り出せる区間がない、または目的の音と違う |

無人設定で人の声を 1 か所でも確認したら `USE_FULL` にしない。短い 1 か所だけで、残りを試聴して声がなければ `USE_SEGMENTS`（例：fs243665）。声が何か所にも出るなら、検知できない小さな声も残りやすいので `REJECT`（例：fs487004）。スキャン結果だけを理由に `REJECT` にしない。

**区間判定**（切り出す区間ごと）

| 判定 | 意味 |
|---|---|
| `proposed` | スキャナか人が挙げた候補。使わない |
| `approved` | 区間全体を試聴し、証跡がある。使える |
| `rejected` | 試聴して不採用にした |

## 試聴証跡（必須）

`approved` の素材と区間には、直接試聴（`method: direct_listening`）の記録を必ず付ける。次の 4 点をそろえる。1 つでも欠ければ `HOLD` か `proposed` のままにする。

- **試聴者**：人名かエージェント名
- **範囲**：原音の先頭から数えた開始秒と終了秒。承認する範囲全体を覆うこと（複数の記録の合計でもよい。両端の端数は 0.1 秒まで）
- **原音の SHA-256**：スキャン結果の `sha256`。原音が変わったら承認は無効
- **日時**：タイムゾーン付きの ISO 8601

聴いていない範囲や日時を推測で埋めない。`prepare_audio_pool.py` はこれらを検査し、欠けや不正があれば何も書かずに止まる。

## 出力レポート

```markdown
## 音声監査：<シーン名>
設定：<時間帯／無人・有人／屋内・屋外／天候／地表／履物>

| スロット | 順位 | ファイル | ファイル判定 | 使う区間（判定） | 試聴した範囲 | 聴こえた音（秒数） |
|---|---|---|---|---|---|---|

- 除外記録と試聴証跡：<保存先>
- 切り出し後の再試聴：<済／未。範囲と結果>
- 最終監査：<混入残り／つなぎ目／音切れ／段差／同期>
- 未確認事項：<なければ「なし」>
```
