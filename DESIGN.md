---
name: context-foundation
description: コードと設計文書を言葉で引く、この PC の中だけで動く検索の画面
colors:
  ground: "#f4f5f7"
  surf: "#ffffff"
  shelf: "#f8f9fa"
  raise: "#f0f2f4"
  high: "#e3e6ea"
  chip: "#eceef2"
  well: "#f6f7f9"
  ink: "#1a1d21"
  mute: "#555d68"
  faint: "#636b76"
  hair: "#eceef1"
  line: "#d9dde3"
  field: "#c9ced6"
  accent: "#1a1d21"
  accent-ink: "#ffffff"
  focus: "#2f6fdf"
  lnno: "#687079"
  mark-bg: "#ffe69b"
  mark-ink: "#1a1d21"
  mark-line: "#e8c65a"
  warn: "#8a4b00"
  warn-bg: "#fcf1de"
  err: "#a1261d"
  err-bg: "#fce8e5"
  ok: "#1e6b3c"
  info-bg: "#eaf0f8"
  select-bg: "#cfe0fb"
  scroll: "#c4c9d0"
  ground-dark: "#131518"
  surf-dark: "#1b1e22"
  shelf-dark: "#1f2226"
  raise-dark: "#25292e"
  high-dark: "#2f343a"
  chip-dark: "#2a2f35"
  well-dark: "#15171a"
  ink-dark: "#e7e9ec"
  mute-dark: "#a3aab4"
  faint-dark: "#8a929d"
  hair-dark: "#262a2f"
  line-dark: "#343940"
  field-dark: "#3d434b"
  accent-dark: "#e7e9ec"
  accent-ink-dark: "#131518"
  focus-dark: "#8ab4ff"
  lnno-dark: "#7f8792"
  mark-bg-dark: "#5a4510"
  mark-ink-dark: "#ffe7a3"
  mark-line-dark: "#5a4510"
  warn-dark: "#f2b45a"
  warn-bg-dark: "#2e2617"
  err-dark: "#ff8f84"
  err-bg-dark: "#33201e"
  ok-dark: "#7fd19b"
  info-bg-dark: "#1e2733"
  select-bg-dark: "#3a4d6e"
  scroll-dark: "#3a3f46"
  s0: "#c2413a"
  s1: "#2a72b8"
  s2: "#2b7d45"
  s3: "#8f6510"
  s4: "#7350b8"
  s5: "#137680"
  s6: "#a83a73"
  s7: "#85563a"
  swatch-ink: "#ffffff"
typography:
  display:
    fontFamily: "Cascadia Mono, Cascadia Code, ui-monospace, SF Mono, Menlo, Consolas, BIZ UDGothic, MS Gothic, monospace"
    fontSize: "28px"
    fontWeight: 700
    lineHeight: "40px"
    letterSpacing: "-0.02em"
    fontFeature: "tnum"
  headline:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "17px"
    fontWeight: 650
    lineHeight: 1.4
  title:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "17px"
    fontWeight: 400
    lineHeight: 1.4
  body:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.5
  body-mono:
    fontFamily: "Cascadia Mono, Cascadia Code, ui-monospace, SF Mono, Menlo, Consolas, BIZ UDGothic, MS Gothic, monospace"
    fontSize: "14px"
    fontWeight: 600
    lineHeight: 1.45
  button:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "14px"
    fontWeight: 600
  label:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "12.5px"
    fontWeight: 600
  caption:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "12.5px"
    fontWeight: 400
    lineHeight: 1.5
  code:
    fontFamily: "Cascadia Mono, Cascadia Code, ui-monospace, SF Mono, Menlo, Consolas, BIZ UDGothic, MS Gothic, monospace"
    fontSize: "12.5px"
    fontWeight: 400
    lineHeight: "20px"
  swatch-name:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, -apple-system, Yu Gothic UI, Hiragino Sans, Noto Sans JP, Meiryo, sans-serif"
    fontSize: "11.5px"
    fontWeight: 600
    lineHeight: "14px"
    letterSpacing: "0.01em"
  swatch-range:
    fontFamily: "Cascadia Mono, Cascadia Code, ui-monospace, SF Mono, Menlo, Consolas, BIZ UDGothic, MS Gothic, monospace"
    fontSize: "14px"
    fontWeight: 650
    lineHeight: "19px"
    fontFeature: "tnum"
  micro:
    fontFamily: "Cascadia Mono, Cascadia Code, ui-monospace, SF Mono, Menlo, Consolas, BIZ UDGothic, MS Gothic, monospace"
    fontSize: "11.5px"
    fontWeight: 400
    lineHeight: "15px"
rounded:
  dot: "3px"
  chip: "7px"
  ctl: "8px"
  row: "10px"
  field: "12px"
  panel: "14px"
  pill: "999px"
spacing:
  pad: "24px"
  pad-canvas: "16px"
  pad-narrow: "12px"
  gap: "12px"
  panel-gap: "14px"
  col-rank: "28px"
  col-label: "112px"
  col-how: "96px"
  col-lines: "52px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.accent-ink}"
    typography: "{typography.button}"
    rounded: "{rounded.ctl}"
    padding: "0 14px"
    height: "36px"
  button-secondary:
    backgroundColor: "{colors.raise}"
    textColor: "{colors.ink}"
    typography: "{typography.button}"
    rounded: "{rounded.ctl}"
    padding: "0 14px"
    height: "36px"
  button-secondary-hover:
    backgroundColor: "{colors.high}"
  button-small:
    typography: "{typography.label}"
    rounded: "{rounded.ctl}"
    padding: "0 12px"
    height: "30px"
  search-field:
    backgroundColor: "{colors.surf}"
    rounded: "{rounded.field}"
    padding: "6px"
  search-input:
    textColor: "{colors.ink}"
    typography: "{typography.title}"
    padding: "0 10px"
    height: "40px"
  search-submit:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.accent-ink}"
    typography: "{typography.button}"
    rounded: "{rounded.ctl}"
    padding: "0 18px"
    height: "40px"
  mode-segment:
    backgroundColor: "{colors.well}"
    rounded: "{rounded.ctl}"
    padding: "3px"
  mode-segment-item:
    textColor: "{colors.mute}"
    typography: "{typography.label}"
    rounded: "{rounded.ctl}"
    padding: "0 14px"
    height: "34px"
  mode-segment-item-active:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.accent-ink}"
  view-switch:
    backgroundColor: "{colors.surf}"
    rounded: "{rounded.row}"
    padding: "3px"
  view-switch-item:
    textColor: "{colors.mute}"
    typography: "{typography.label}"
    rounded: "{rounded.chip}"
    padding: "0 14px"
    height: "28px"
  view-switch-item-active:
    backgroundColor: "{colors.high}"
    textColor: "{colors.ink}"
  swatch:
    backgroundColor: "{colors.chip}"
    textColor: "{colors.ink}"
    rounded: "{rounded.chip}"
    width: "{spacing.col-label}"
  swatch-head-active:
    backgroundColor: "{colors.s0}"
    textColor: "{colors.swatch-ink}"
    typography: "{typography.swatch-name}"
    padding: "4px 8px 5px"
  swatch-head-rest:
    textColor: "{colors.ink}"
    typography: "{typography.swatch-name}"
    padding: "4px 8px 5px"
  swatch-range:
    textColor: "{colors.ink}"
    typography: "{typography.swatch-range}"
    padding: "3px 8px 4px"
  swatch-large:
    backgroundColor: "{colors.chip}"
    rounded: "{rounded.row}"
    width: "200px"
  swatch-large-range:
    typography: "{typography.display}"
    padding: "0 12px 8px"
  folder-filter:
    backgroundColor: "{colors.raise}"
    textColor: "{colors.ink}"
    rounded: "{rounded.pill}"
    padding: "0 10px 0 7px"
    height: "28px"
  folder-filter-off:
    textColor: "{colors.mute}"
    rounded: "{rounded.pill}"
  result-row:
    rounded: "{rounded.row}"
    padding: "8px 12px 8px 10px"
  result-row-selected:
    backgroundColor: "{colors.raise}"
  file-group:
    backgroundColor: "{colors.shelf}"
    rounded: "{rounded.field}"
  panel:
    backgroundColor: "{colors.surf}"
    rounded: "{rounded.panel}"
  code-panel:
    backgroundColor: "{colors.well}"
    textColor: "{colors.ink}"
    typography: "{typography.code}"
    rounded: "{rounded.row}"
    padding: "10px 0"
  notice-info:
    backgroundColor: "{colors.info-bg}"
    rounded: "{rounded.row}"
    padding: "9px 12px"
  notice-warn:
    backgroundColor: "{colors.warn-bg}"
    rounded: "{rounded.row}"
    padding: "9px 12px"
  notice-error:
    backgroundColor: "{colors.err-bg}"
    textColor: "{colors.ink}"
    rounded: "{rounded.row}"
    padding: "9px 12px"
  status-pill:
    backgroundColor: "{colors.surf}"
    textColor: "{colors.mute}"
    typography: "{typography.caption}"
    rounded: "{rounded.pill}"
    padding: "1px 10px 1px 9px"
  recent-query:
    backgroundColor: "{colors.surf}"
    textColor: "{colors.ink}"
    typography: "{typography.caption}"
    rounded: "{rounded.pill}"
    padding: "2px 12px"
    height: "28px"
  recent-query-current:
    backgroundColor: "{colors.raise}"
  text-field:
    backgroundColor: "{colors.well}"
    textColor: "{colors.ink}"
    typography: "{typography.code}"
    rounded: "{rounded.ctl}"
    padding: "0 10px"
    height: "32px"
---

# Design System: context-foundation

## Overview

**Creative North Star: "色見本帳(Swatch Deck)"**

結果の 1 件 1 件を、印刷所の色見本帳の札として読ませます。札の上の段はフォルダの色と名前、下の段は場所の番号(行の範囲)です。利用者は行の頭の札を縦に追い、色でフォルダを、番号で行の範囲を見分けます。選んだ 1 件だけ札が本来の色になり、ほかの札は色を落として控えます。

主な置き場は GitHub Copilot app の暗い canvas です。地は app に揃えた墨の暗さ(明るい配色では紙に近い白)で、面は明るさの段だけで分けます。結果の間に区切りの線は引きません。線で囲った箱を積み重ねる組み方と、どの道具にもある灰色のカードの一覧の、どちらにも寄せません。色を持つのは札(場所)だけで、操作の色は札と競わない墨の反転 1 つです。

密度は高めです。1 行に順位・札・ファイル名とディレクトリ・シグネチャ・当たり方・行数の棒が並びます。字は決まった段の大きさだけを使い、数と場所は等幅の字で桁を揃えます。動きは、選んだ行が開くときの短い現れ方と、色の切り替えだけです。

**Key Characteristics:**
- 面は明るさの段(地 → 面 → 浮いた面 → 押した面)だけで分け、結果の間に線を引かない
- 色は 8 色の札だけ。場所(フォルダ、または索引のフォルダが 1 つのときはパスの頭の段)にだけ使う
- 選んだ・指した行だけ札が本来の色に白い字。ほかは面の色に混ぜて控え、字は墨
- 操作の色は 1 つ。墨の反転(明るい配色では墨の地に白い字、暗い配色では白に近い地に墨の字)
- 字の大きさは 11.5 / 12.5 / 14 / 17 / 28 px の段だけ。数と場所は等幅で桁を揃える
- 外部のフォント・画像・スクリプトを読み込まない。システムの書体だけ

## Colors

無彩色の明るさの段の上に、フォルダを表す 8 色の札だけが色を持つ配色です。明るい配色と暗い配色で、同じ名前の値が同じ役割を持ちます(暗い配色の値は `-dark` の付いた名前)。札の 8 色だけは両方の配色で同じ値です。

### Primary
- **墨の反転(Inverted Ink)** (`accent` / `accent-dark`): 操作の色はこれ 1 つです。検索のボタン、選んでいる検索の方法、主なボタンの地に使い、字は `accent-ink` にします。明るい配色では墨の地に白い字、暗い配色では白に近い地に墨の字になり、どちらも札の色と競いません。ホバーは色を替えず、不透明度を 0.88 に落とします。

### Secondary
- **札の 8 色(Swatch Inks)** (`s0` 朱・`s1` 藍・`s2` 緑・`s3` 黄土・`s4` 菫・`s5` 青緑・`s6` 臙脂・`s7` 焦茶): マットな札の色です。どれも白い字を載せて 5:1 以上の濃さにしてあります(最も低い藍で 5.0:1)。使うのは場所を表すところだけです。結果の行の札の上の段、本文の側の大きな札、絞り込みとフォルダの表の小さな色の見本。フォルダには索引のフォルダの並び順で色を割り当てます。索引のフォルダが 1 つだけのときは、どの札も同じになって何も伝えないので、パスの頭の段(最初のディレクトリ名)を札の名前にし、その名前から決まった計算(安定したハッシュ)で色を選びます。色のほかに、名前を必ず書きます。
- **札の字(Swatch White)** (`swatch-ink`): 本来の色の札の上の段に載せる白い字です。

### Neutral
- **地(Ground)** (`ground`): 画面の一番下の面。見出しの段と検索欄の周りもこの面で、帯にしません。
- **面(Surface)** (`surf`): 結果の列・本文の側・設定の面・検索欄の地。地より一段明るい(暗い配色では一段明るい灰)面です。
- **棚(Shelf)** (`shelf`): 同じファイルの結果が続くときにまとめる面、言い換えの案内、設定の面の脚、フォルダ選びの表。面より半段だけ違う明るさです。
- **浮いた面(Raise)** (`raise`): ホバーした行と選んだ行、2 番手のボタン、作業フォルダの札、絞り込みの札、`kbd`。
- **押した面(High)** (`high`): 浮いた面の上のボタン、押している表示の切り替え、2 番手のボタンのホバー。
- **札の台(Chip)** (`chip`): 札の下の段の地。控えている札の上の段は、札の色をこの色に混ぜて作ります。
- **井戸(Well)** (`well`): 本文のコード、検索の方法の切り替えの台、入力欄。面より沈んだ明るさです。
- **墨(Ink)** (`ink`)、**控え(Mute)** (`mute`)、**かすれ(Faint)** (`faint`): 字の 3 段です。控えは補足と見出しの項目名、かすれは順位の数・入力欄の見本の字・「/」の区切り。かすれは浮いた面の上でも 4.6:1 以上です。
- **髪の線(Hair)** (`hair`)、**線(Line)** (`line`)、**欄の縁(Field)** (`field`): 線を使うのは設定の台帳と表の行の間、検索欄の縁、入力欄の縁、行数の棒だけです。
- **焦点(Focus)** (`focus`): キーボードの焦点の輪と入力の点滅。
- **行番号(Line Number)** (`lnno`): 本文のコードの行番号。

### 状態の色
- `warn` / `warn-bg`(索引の後に変わった印・注意)、`err` / `err-bg`(無くなったファイル・サーバーが終わっている)、`ok`(意味の検索が使える・終わった)、`info-bg`(知らせ)、`mark-bg` / `mark-ink` / `mark-line`(本文の中の当たった語)、`select-bg`(文字の選択)。状態の色は、どれも頭の印の形か言葉と一緒に使います。

### Named Rules
**The Swatch Is Location Rule.** 札の 8 色は場所(フォルダ、またはパスの頭の段)だけを表します。状態・順位・種類・操作に札の色を使いません。

**The One Selected Swatch Rule.** 本来の色の札は、選んだ行と、いま指している行と、本文の側の大きな札だけです。ほかの行の札は、札の色を札の台の色に 38% だけ混ぜ(`color-mix(in oklab, 札の色 38%, chip)`)、字を墨にします(控えた札の上の墨の字は、両方の配色で 7.7:1 以上)。

**The Inverted Ink Rule.** 操作の色は墨の反転 1 つです。2 つ目の色の付いたボタンを作りません。

**The Never Colour Alone Rule.** 状態は色だけで伝えません。意味の検索の状態は頭の印の形(塗り: 使える、輪: 読み込み中、横棒: 使えない)、使えない検索の方法は打ち消し線、いま出ている問いは縁取りと太字、絞り込みで外したフォルダは点線の縁と輪の見本で示します。

## Typography

**本文の書体:** Segoe UI Variable Text(Segoe UI、system-ui、Yu Gothic UI、Hiragino Sans、Noto Sans JP、Meiryo へ)
**等幅の書体:** Cascadia Mono(Cascadia Code、ui-monospace、SF Mono、Menlo、Consolas、BIZ UDGothic、MS Gothic へ)

**Character:** どちらもシステムの書体で、外から読み込みません。言葉は本文の書体、場所・数・識別子・コードは等幅の書体です。重さは 400 / 600 / 650 / 700 を使い分け、大きさではなく重さで強弱を付けるところが多いです。

### Hierarchy
- **Display**(等幅 700、28px、行の高さ 40px、字間 -0.02em、桁揃え): 本文の側の大きな札の、行の範囲の数だけ。
- **Headline**(650、17px、1.4): はじめ・0 件・言い換えの案内・設定の面の見出し、サーバーが終わったときの見出し。
- **Title**(400、17px、1.4): 検索欄の入力と、本文の側のシグネチャ。狭い幅でも入力欄は 17px のままにします(16px より小さいと iOS が拡大するため)。
- **Body**(400、14px、1.5): 画面の基本の字。ボタン(600、14px)と製品の名前(650、14px)もこの段です。
- **Body Mono**(等幅 600、14px、1.45): 結果の行のシグネチャ、台帳の値、フォルダの名前。
- **Label / Caption**(600 または 400、12.5px): 補足・件数・当たり方・検索の方法・表示の切り替え・小さなボタン・本文のコード(等幅 12.5px、行の高さ 20px)。
- **Micro**(11.5px): 札の上の段のフォルダ名(600、字間 0.01em)、札の下の段のファイル名とディレクトリ(等幅)、まとまりの件数、`kbd`、「続きがあります」。

### Named Rules
**The Fixed Steps Rule.** 字の大きさは 11.5 / 12.5 / 14 / 17 / 28 px の段だけです。例外は行の範囲の数を札に収めるための段(大きな札で 24 / 21 / 18 / 16px、狭い本文の側で 20 / 19 / 17 / 16 / 14px、行の札で 12 / 11px)だけで、桁数で決まり、数を切らないために使います。ほかの場所に新しい大きさを足しません。

**The Tabular Numbers Rule.** 順位・行の範囲・件数・時間・行番号・表の数は、等幅の書体と `tabular-nums` で桁を揃えます。

## Layout

画面は 1 枚で、上から見出しの段・検索欄の段・作業の場所(結果 | 本文)・最近の問いの段です。外側の余白は `pad`(24px)で、面と面の間は 14px です。

- **1024px 以上**: 作業の場所を 2 列(結果 1.42 : 本文 1)にします。高さも 620px 以上あれば、画面の高さに収め、結果の列と本文の側をそれぞれ送ります。低い画面(620px 未満)ではページを流し、本文の側を見えるところに貼りつけます。
- **1024px 未満**(Copilot app の canvas はおよそ 816px): 1 列にして本文の側を出さず、選んだ結果をその行の中で開きます(札・開く・写す・シグネチャ・本文)。最近の問いの段は下に貼りつき、行が隠れないよう下の送りの余白を 72px 取ります。760〜1023px では外側の余白を 16px にし、設定の表示も 1 列にします。
- **760px 未満**(電話・細いパネル): 外側の余白を 12px にし、見出しの段を 2 段に組み直し、検索欄は 1 段目に入力とボタン、2 段目に検索の方法を置きます。
- **結果の列の幅で組み替える**(container query): 600px 以下で当たり方を 2 行目に入れ、440px 以下で順位と札の列を詰め、340px 以下で札をさらに狭めます。本文の側が 500px 以下なら、大きな札を横 1 行に寝かせます。
- **結果の行の列**: 順位 28px・札 112px・残り(ファイル名とシグネチャ / 当たり方 96px / 行数 52px)。列の見出しは出しません。
- **件数の段**: 検索欄の右に「いま見えている範囲 / 件数」(例: 1–9 / 20 件)を出します。辞書の柱のように、送ると変わります。
- **指で押す画面**(pointer: coarse): 表示の切り替え・設定のボタン・フォルダの行の高さを 44px に広げます。

## Elevation & Depth

影は使いません。深さは明るさの段だけで表します(地 → 面 → 棚 → 浮いた面 → 押した面、沈むほうは井戸)。浮いた面の上に置くボタンは一段明るい押した面に、知らせの面の上のボタンは逆に面の明るさに替えて、地と区別します。影の形で書いてあるのは、検索欄の 1px の縁と焦点の輪(`inset 0 0 0 1px` と `0 0 0 2px focus`)、`kbd` の下の 1px、当たった語の 1px の縁、下に貼りつく最近の問いの段の上の 1px の髪の線だけで、どれも線の代わりです。下に貼りつく段だけは、地を 92% にして 8px ぼかします。

### Named Rules
**The No-Line Results Rule.** 結果の間に区切りの線を引きません。行は 2px の間とホバー・選択の面の明るさで分け、同じファイルの続きは棚の面でまとめます。線を引くのは、設定の台帳と表の行の間(1px の髪の線)だけです。

**The Brightness Steps Rule.** 新しい面は、既存の明るさの段から選びます。影や枠線で浮かせません。

## Shapes

角はすべて丸く、大きな面ほど大きく丸めます。札は 7px、ボタン・検索の方法・入力欄は 8px、結果の行・知らせ・本文のコード・大きな札は 10px、検索欄とまとまりの面は 12px、結果の列・本文の側・設定の面は 14px です。小さな札(作業フォルダ・絞り込み・意味の検索の状態・最近の問い)は丸い端(pill)にします。色の見本の小さな四角は 3px です。札は角の中で上の色の段と下の数の段に分かれ、はみ出しは切り取ります(長い名前は「…」で切ります)。

## Components

### Buttons
- **Shape:** 角の少し丸い四角(8px)。高さ 36px、小さいものは 30px。
- **Primary:** 墨の反転の地に `accent-ink` の字、600 の 14px。主な操作だけ(検索・開く・索引を作る)。
- **Secondary:** 浮いた面の地に墨の字。ホバーで押した面に替えます。
- **Hover / Focus / Active:** 主なボタンはホバーで不透明度 0.88、押すと 1px 下がります。焦点は 2px の焦点の色の輪を 2px 離して付けます。使えないときは不透明度 0.5〜0.6。

### Search Field
- **Style:** 角を 12px 丸めた 1 つの面(面の色)の中に、入力(17px、高さ 40px)・検索の方法の切り替え・検索のボタンを並べます。縁は 1px の髪の線、ホバーで線の色に濃くします。
- **Focus:** 入力そのものには輪を付けず、面全体に 2px の焦点の輪を付けます。入力の誤りの文は面の中の 2 段目に、方法が使えない理由は 3 段目に出します。

### Mode Segment(検索の方法)
- **Style:** 井戸の色の台(8px、内側 3px)に、hybrid・keyword・semantic の 3 つを並べます。選んでいるものは墨の反転の地。
- **State:** 使えない方法は、かすれの字と打ち消し線。ホバーで浮いた面。表示の切り替え(検索 | 設定)も同じ形で、面の色の台に、押しているものを押した面にします。

### Swatch(色の札。この画面の署名の部品)
- **Style:** 112px 幅、角 7px。上の段はフォルダの色の地にフォルダ名(11.5px、600)、下の段は札の台の地に行の範囲(等幅 650、14px、右寄せ、桁揃え)。押すと場所を写します(カーソルは写すの形)。
- **State:** 控えている札は上の段を混ぜた色に墨の字、選んだ・指した行では本来の色に白い字(切り替えは 160ms)。ホバーで 1px 浮きます。
- **大きな札:** 本文の側に 200px 幅、角 10px。上の段にフォルダ名、中にファイル名(等幅 12.5px)、下に行の範囲(Display の段)。いつも本来の色です。

### Chips(絞り込みと最近の問い)
- **絞り込み:** 丸い端、高さ 28px、浮いた面の地に等幅 600 の 12.5px のフォルダ名と色の見本と件数。外したフォルダは地を消し、点線の縁と、輪だけの見本にし、レ点を消します。
- **最近の問い:** 丸い端、面の色の地。いま出ている問いは浮いた面に 1px の控えの縁と太字。

### Cards / Containers
- **Corner Style:** 結果の列・本文の側・設定の面は 14px。
- **Background:** 面の色。まとまり(同じファイルの続き)は棚の面で 12px。
- **Shadow Strategy:** 影なし(Elevation & Depth の通り)。
- **Border:** なし。強制色のモードでだけ 1px の縁を付けます。
- **Internal Padding:** 本文の側 18px 20px、設定の面の見出し 16px 20px、台帳の行 10px 20px。

### Result Row
- 順位(等幅、かすれ)・札・ファイル名を先にしたファイル名とディレクトリ・シグネチャ(等幅 600 の 14px)・当たり方・行数を 1 行に並べます。行は角 10px で、ホバーと選択で浮いた面になります。選んだ行は順位を墨の太字にし、行数の棒を控えの色にします。
- **行数の棒:** 数の下に高さ 3px の棒を置き、長さを行数に合わせます(`--lc` は 0〜1、80 行で一杯、4px〜44px)。
- **その場で開く:** 選んだ行の中で本文の頭を開きます(200ms で上から現れる)。1024px 未満では札・操作・シグネチャ・本文まで開きます。

### Inputs / Fields
- **Style:** 井戸の色の地に 1px の欄の縁、角 8px、等幅の 12.5px(場所を写す欄・フォルダのパスの欄)。
- **Focus:** 焦点の輪を内側に寄せて付けます。
- **Disabled:** 不透明度 0.6。

### Notices(知らせ)
- 角 10px の色の付いた面に、頭の印と文とボタン。知らせ・注意・誤りの 3 つで、地はそれぞれ `info-bg` / `warn-bg` / `err-bg`、印の色は焦点・注意・誤りの色です。サーバーが終わったときは、誤りの地の大きな面(角 12px)に Headline の見出しを出し、見出しの段の状態の札も墨の反転に替えます。

### Ledger(設定の表示)
- 面(角 14px)の中に、項目名(12.5px、控え)と値を 2 列に並べ、行の間だけ 1px の髪の線を引きます。フォルダの表も同じで、数は右寄せの等幅です。面の脚は棚の色。

### Getting Started(はじめの手順)
- 用意か索引がまだの状態で開いたときだけ、設定の表示の頭に出す面です。用意・索引づくり・意味の検索・検索の 4 手順を、28px の丸い印と名前と 1 行の説明で並べ、印の間を 2px の線でつなぎます。印の形と言葉で状態を分けます: 済みは棚の色の地にチェック、いまは墨の反転の地に番号、これからは髪の縁に番号、任意は破線の縁です。状態の言葉(済み・いま・これから・任意)は、印の隣に必ず出します。620px 未満の幅では縦に並べ、線も縦にします。索引ができたら「検索を始める」を出し、検索に移ったら面を消します。
- 埋め込みモデルが無いときのモデルの面には、入手先・ライセンス・大きさと、取得のコマンド(井戸の色の地の等幅)を出し、「コマンドを写す」で写せるようにします。画面からは取得しません。

### Code Panel(本文)
- 井戸の色の地、角 10px、等幅の 12.5px / 行の高さ 20px、タブは 4 字。行番号は右寄せの桁揃えで選べません。当たった語は `mark-bg` の地に 1px の縁。本文は必ず文字として出します。

## Do's and Don'ts

### Do:
- **Do** 新しい面は明るさの段(`ground` / `surf` / `shelf` / `raise` / `high` / `chip` / `well`)から選び、両方の配色で同じ名前を使う。
- **Do** 札の色は場所にだけ使い、色のほかに名前を必ず書く。
- **Do** 選んだ・指した行の札だけを本来の色に白い字にし、ほかは 38% に混ぜて墨の字で控える。
- **Do** 数と場所は等幅の書体と `tabular-nums` で桁を揃える。
- **Do** 状態は形・言葉・縁取り・太さと一緒に伝える(色だけにしない)。
- **Do** 焦点は 2px の焦点の色の輪で示し、輪を面の外か内に必ず見えるように置く。
- **Do** 動きは 200ms の開く現れ方と 120〜160ms の色の切り替えだけにし、`prefers-reduced-motion` ではすべて止める。
- **Do** 強制色のモードでは、面・札・検索欄に 1px の縁を足し、選んだ行に Highlight の輪を付ける。

### Don't:
- **Don't** 結果の間に区切りの線を引かない。線は設定の台帳と表の行の間だけ。
- **Don't** 影で面を浮かせない。
- **Don't** 札の 8 色を状態・順位・種類・ボタンに使わない。
- **Don't** 操作の色を墨の反転のほかに足さない。
- **Don't** 11.5 / 12.5 / 14 / 17 / 28 px の段のほかの字の大きさを足さない(行の範囲を札に収める段を除く)。
- **Don't** 外部のフォント・画像・スクリプトを読み込まない。インラインの style と script も使わない(CSP)。
- **Don't** 線で囲った箱の積み重ねや帯で、画面を区切らない。
