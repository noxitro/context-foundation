---
name: context-foundation
description: コードと設計文書を言葉で引く、この PC の中だけで動く検索の画面
colors:
  bg: "#ffffff"
  bg-2: "#f6f7f9"
  pop: "#ffffff"
  hover: "rgba(31, 35, 40, 0.05)"
  sel: "#e7f0fd"
  line: "#e4e7eb"
  line-2: "#cfd4da"
  field: "#868f99"
  text: "#1f2328"
  text-2: "#57606a"
  text-3: "#5f6872"
  accent: "#0969da"
  primary: "#1f2328"
  primary-ink: "#ffffff"
  mark: "#fff0a3"
  ok: "#1a7f37"
  warn: "#8a5a00"
  warn-bg: "#fff6d6"
  err: "#c9252d"
  err-bg: "#ffecea"
  info-bg: "#e8f2fe"
  bg-dark: "#16181b"
  bg-2-dark: "#1c1f23"
  pop-dark: "#22262b"
  hover-dark: "rgba(230, 232, 235, 0.06)"
  sel-dark: "#1e2a3b"
  line-dark: "#2a2e34"
  line-2-dark: "#3b4047"
  field-dark: "#6b7280"
  text-dark: "#e6e8eb"
  text-2-dark: "#a8b0ba"
  text-3-dark: "#8d959f"
  accent-dark: "#5aa2ff"
  primary-dark: "#e6e8eb"
  primary-ink-dark: "#16181b"
  mark-dark: "#5b4a10"
  ok-dark: "#4cc26a"
  warn-dark: "#e6b450"
  warn-bg-dark: "#2d2615"
  err-dark: "#ff8a80"
  err-bg-dark: "#3a1f1e"
  info-bg-dark: "#172638"
typography:
  title:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.5
  body:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.5
  query:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "14px"
    fontWeight: 400
  caption:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "12px"
    fontWeight: 400
  code:
    fontFamily: "Cascadia Mono, Cascadia Code, ui-monospace, SF Mono, Menlo, Consolas, BIZ UDGothic, MS Gothic, monospace"
    fontSize: "12.5px"
    lineHeight: 1.6
  row:
    fontFamily: "Cascadia Mono, Cascadia Code, ui-monospace, SF Mono, Menlo, Consolas, BIZ UDGothic, MS Gothic, monospace"
    fontSize: "12px"
rounded:
  ctl: "6px"
  field: "8px"
  panel: "10px"
  pill: "999px"
spacing:
  pad: "16px"
  pad-narrow: "12px"
  settings-width: "720px"
  settings-label: "160px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.primary-ink}"
    rounded: "{rounded.ctl}"
    padding: "3px 12px"
    height: "30px"   # 1 行のとき。入りきらない文言は折り返して縦に伸びる
  button-secondary:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.text}"
    rounded: "{rounded.ctl}"
    padding: "3px 12px"
    height: "30px"   # 1 行のとき。入りきらない文言は折り返して縦に伸びる
  search-field:
    backgroundColor: "{colors.bg}"
    rounded: "{rounded.field}"
    height: "34px"
  result-row:
    textColor: "{colors.text-2}"
    typography: "{typography.row}"
  result-row-selected:
    backgroundColor: "{colors.sel}"
    textColor: "{colors.text}"
  popover:
    backgroundColor: "{colors.pop}"
    rounded: "{rounded.panel}"
  code-panel:
    backgroundColor: "{colors.bg-2}"
    rounded: "{rounded.field}"
    typography: "{typography.code}"
  notice-warn:
    backgroundColor: "{colors.warn-bg}"
    textColor: "{colors.warn}"
---

# Design System: context-foundation

## Overview

**North Star: 「見慣れた検索欄」**

VS Code の検索欄と GitHub のコード検索と同じ読み方にします。上に検索欄、左にファイルごとにまとめた結果、右に選んだ箇所の本文。初めて開いた人が、説明を読まずに使える形を優先します。この画面だけの見立て(色の札・順位の列・行数の棒など)は持ち込みません(0.8.4〜0.8.7 の「色見本帳」の画面は、読み方を覚えるまで使いにくかったので、0.8.8 でやめました)。

主な置き場は GitHub Copilot app の暗い canvas です。明るい配色と暗い配色の両方で、同じ名前の値が同じ役割を持ちます(暗い配色の値は `-dark` の付いた名前)。

**Key Characteristics:**
- 1 つの画面に、主な操作は 1 つ(検索欄)。ほかの操作は、それが要る場所の近くに小さく置く
- 結果は「ファイル名 → 当たった行(行番号と宣言)」の 2 段だけ
- 色は意味のあるところだけ: 問いの語の印(黄)、選んだ行の地(青の淡い地と左の線)、状態の点(緑・黄・灰)、注意と誤りの地
- 知らせることが無いときは、何も出さない(索引の古さ・意味の検索の状態・最近の問いは、知らせることがあるときだけ)
- 設定は 1 列の「名前 | 値」の行。細かい情報は「詳しく」に畳む
- 外部のフォント・画像・スクリプトを読み込まない。システムの書体だけ

## Colors

### Primary
- **墨(Primary)** (`primary` / `primary-dark`): 主なボタンの地。明るい配色では墨の地に白い字、暗い配色では白に近い地に墨の字。1 つの面に 1 つまで(例: 索引が古いときの「更新する」、索引を作る、検索を始める)。

### Accent
- **青(Accent)** (`accent`): focus の輪、検索欄の focus、選んだ行の左の線、絞り込みのチェック、「すべてのフォルダで引く」。操作の色ではなく、「いまここ」を示す色です。

### Neutral
- **地(bg)**: 画面の地。検索欄とボタンの地もこれ。
- **面(bg-2)**: 本文の箱、はじめの案内の枠、進み具合の欄、件数の札。
- **浮いた面(pop)**: フォルダの絞り込みの一覧(影を付ける唯一の面)。
- **線(line / line-2)**: 区切りの線(上の段の下、結果の上の行の下、2 列の間、設定の行の間)と、ボタンの枠。
- **入力欄の枠(field)**: 検索欄と入力欄の枠。地との比を 3:1 以上にする(WCAG 1.4.11)。
- **字(text / text-2 / text-3)**: 本文、補う字、もっと控える字(行番号・パス・件数)。text-3 も、どの地(選んだ行・hover・面)の上でも 4.5:1 以上にする。

### 状態の色
- **印(mark)**: 問いの語に当たったところ。結果の行と本文の両方で使う。印の上の字は text(暗い配色の text-2 では 4.5:1 に届かない)。
- **ok / warn / err**: 状態の点と、注意・誤りの字。warn と err には淡い地(`warn-bg` / `err-bg`)を対にする。
- **info-bg**: 「引き直せます」などの案内の地。

### Named Rules
- **The Quiet Rule.** 知らせることが無いときは出さない。「索引の後の変更なし」「意味の検索: 使えます」のような「問題が無い」ことの知らせは、検索の画面には出さない(設定の表示の状態の行で分かる)。
- **The One Primary Rule.** 墨の地のボタンは、1 つの面に 1 つまで。

## Typography

本文はシステムの書体(Windows では Segoe UI と Yu Gothic UI)、コード・パス・行番号は等幅(Cascadia Mono)。太さは 400 と 600 の 2 つ(ボタンの字だけ 500)。

### Hierarchy
- **title** 15px / 600: 設定の項の見出し
- **query** 14px: 検索欄の字、作業フォルダの名前(600)
- **body** 13px: ほとんどの字
- **row** 12px 等幅: 結果の行の宣言
- **code** 12.5px 等幅 / 行の高さ 1.6: 本文
- **caption** 12px: 補う字(行番号・パス・件数・ヒント)

## Layout

- **作業フォルダの名前**: サーバーがページに入れて返す(状態を読む前から上の段に出ている)。名前が後から入って、検索欄や「/ 設定」がずれることはない。22 文字で切るのは、検索欄と同じ段に並ぶとき(640px 以上の検索の表示)だけ。
- **検索の表示(広い画面、1024px 以上)**: 上の段(作業フォルダの名前・検索欄・設定のボタン)→ 結果の上の 1 行(件数・知らせ・絞り込み)→ 2 列(結果 5 : 本文 6)。画面の高さに収め、結果と本文をそれぞれの中で送る。
- **検索の表示(狭い画面、Copilot app の canvas の幅を含む)**: 1 列。選んだ行の下に本文を開く。640px より狭いと、上の段は 2 段になる。1 段目は作業フォルダの名前だけ、2 段目は検索欄と設定のボタン。見た目の並びを DOM の並び(Tab の順)と同じにするため、order では入れ替えない。
- **設定の表示**: 上の段(「検索に戻る」・作業フォルダの名前・「/ 設定」。640px より狭くても 1 段に並べ、名前は入るだけ出して、入りきらない分を「…」で切る。名前に 4em も残らない幅では、名前が「…」だけになる前に、横にはみ出さずに「/ 設定」が次の段に下りる)の下に、幅 720px までの 1 列。項は 索引 → 検索するフォルダ → 埋め込みモデル → この PC の用意 の順。行は「名前(160px)| 値」で、640px より狭いと縦に積む。
- **ごく狭い幅(200px まで)**: どの表示も横にはみ出さない。ボタンの文言は、入りきらなければボタンの中で折り返す。フォルダの絞り込みの一覧は画面の幅に収め、設定の表示のフォルダの選択は 1 列になる。

## Elevation & Depth

影は、フォルダの絞り込みの一覧(浮いた面)だけ。ほかは線と地の明るさで分ける。

## Shapes

角の丸みは 3 段: 6px(ボタン・行の地)、8px(検索欄・本文の箱・知らせ)、10px(枠・浮いた面)。状態の点と件数の札は丸。

## Components

### Search Field
上の段の中ほど。虫めがねのアイコン、問いの欄、右端に検索の方法の選択(組み合わせ・語の一致・意味。API と URL では hybrid・keyword・semantic)。focus で枠が青になり、淡い輪が付く。「検索」のボタンは見えなくしてあり(Enter で引く)、読み上げとキーボードからは使える。

### Result Row
ファイルごとの見出し(ファイル名 600、フォルダは text-3 の小さな字、当たりが 2 件以上なら件数の札)の下に、当たった箇所を 1 行ずつ。行は「行番号(text-3、右揃え)| 宣言(等幅、問いの語に印、はみ出したら … で切る)」。選んだ行は淡い青の地と、左の 2px の青い線。索引の後に変わった・消えたファイルは、行の右端に小さな注意のアイコン。ファイルの順は、そのファイルで最も上の順位の順(同じファイルの当たりは 1 か所にまとめる)。

### Code Panel(本文)
右の列。上に場所(長いときは頭を省き、ファイル名と行の範囲を残す)と、写すボタン・「VS Code で開く」。その下に種類・スコープ・行数の 1 行。本文は面の地の箱に行番号つきで、最初の印が見える所まで送る。

### Folder Filter
結果の上の行の右端。押すと浮いた面の一覧が開き、フォルダごとにチェックで選ぶ。外を押すか Esc で閉じる。索引のフォルダが 1 つのときは出さない。

### Notices(知らせ)
結果の列の頭に、地の色だけの帯で出す(info / warn / error)。引き直すボタンは帯の右端。

### Ledger(設定の表示)
項の見出しと 1 行の説明の下に「名前 | 値」の行。状態の行は、点(緑=使える、黄=更新が要る、灰=まだ無い、青=書き直し中)と短い字。操作は、名前と 1 行の説明を左、ボタンを右に置く行にする。項の全体を変えるボタン(「フォルダを変える」)は、見出しの右。640px より狭いと、ボタンを下に移す。版・置き場・自動の更新の結果などは「詳しく」に畳み、開いたかどうかは描き直しても保つ。前の索引づくりと自動の更新が、うまく終わらなかったときは、その行を畳まずに出す。

選ぶ部品と保存のしかたは、GitHub Primer の [Saving](https://primer.style/product/ui-patterns/saving/) と [Forms](https://primer.style/product/ui-patterns/forms/) に合わせる。フォルダ・モデルと、用意の前の CPU と GPU は、チェックボックスとラジオで選び、左下のボタンを押すまで何も変えない。用意の後の CPU と GPU は、行の右のボタンで入れ替え、始める前にその場で確かめる。選ぶとすぐに変わる設定を足すときは、ラジオではなく、メニューかスイッチにして、同じ行の右に置く。

### Getting Started(はじめに)
用意か索引がまだのときだけ、設定の表示の頭に 1 枠。いま何をするかを 1〜2 文で書く(手順の一覧は出さない)。索引ができた後は「検索を始める」のボタンを出す。

## Do's and Don'ts

### Do:
- 見慣れた道具(VS Code・GitHub)と同じ読み方にする
- 色を使うときは、その色の意味を 1 つに決める
- 問題が無いときは黙る
- 長いパスは頭を省き、ファイル名を残す

### Don't:
- この画面だけの見立て(色の札、順位の列、行数の棒、当たり方の列)を作らない
- 同じ情報を 2 か所に出さない(索引の事実は設定の表示だけ)
- 影・グラデーション・飾りの動きを足さない
- 外部のフォントや画像を読み込まない
