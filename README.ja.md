<p align="center">
  <a href="README.md">English</a> · <b>日本語</b> · <a href="README.zh-CN.md">简体中文</a>
</p>

<h1 align="center">UETranslator</h1>

<p align="center">
  <b>Unreal Engine 4・5 のゲームを自分の言語で。UETranslator はプレイ中にゲームの文字を翻訳します。</b>
</p>

<p align="center">
  <img src="docs/images/overview.png" alt="翻訳プレイの準備ができた UETranslator のウィンドウ" width="760">
</p>

UETranslator はゲームに小さな mod（[UE4SS](https://github.com/UE4SS-RE/RE-UE4SS) と Lua スクリプト）を入れます。mod がゲームの表示する文字を拾い、UETranslator が翻訳し、数秒後に mod が画面の文字を訳文に置き換えます。訳文はすべて保存されるので、同じ文字の翻訳は一度だけです。

> [!IMPORTANT]
> UETranslator はシングルプレイのゲームでのみ使ってください。アンチチートのあるゲームでは、mod があると起動しなかったり、アカウントが BAN されたりすることがあります。

## 機能

- **リアルタイム翻訳**：メニュー、会話、ボタン、リストを翻訳します。ゲームファイルの展開は不要です。
- **3 つの翻訳エンジン**：Google 翻訳（オンライン、無料、アカウント不要）、Opus-MT（オフライン、CPU で動作、かなり高速）、[Ollama](https://ollama.com) を使って自分の PC で動かす AI（オフライン、いちばん自然な訳。GPU の性能に大きく左右される）。
- **手動で修正**：Texts タブに文字と訳文が一覧で並びます。1 行直せば、すぐにゲームに反映されます。
- **エクスポートとインポート**：訳文をまとめて CSV 表として書き出し、表計算ソフトで編集してから読み込み直せます。
- **画像の中の文字**：テクスチャに描かれたタイトル、看板、ボタンを OCR で読み取り、翻訳して描き直します。ゲームでその画面を開き、スキャンキー（初期設定は F8、変更可）を押してください。
- **AI ですべて再翻訳**：まず速い翻訳エンジンでプレイし、あとでゲームを閉じて、大きなモデルにゲーム自身の文字からスタイルガイドを書かせ、ローカルの LLM で全部を翻訳し直します。
- **多くの言語**：日本語、中国語、韓国語、英語から 10 言語へ。Google か AI を使う場合は、Tools タブでさらに 23 言語（実験的）を有効にできます。
- **プレイヤーのために**：ゲームのフォルダーを選ぶだけで必要なものをすべて入れ、「Play translated」のショートカットを作ります。Simple モードは必要なものだけ、Advanced モードはすべての設定を表示します。アプリの画面は 9 言語に対応しています（日本語はまだありません）。

## スクリーンショット

**画像の中の文字**：テスト用のゲームで日本語から英語に翻訳したもの。

<img src="docs/images/images-before-after.jpg" alt="日本語の文字が入った 3 枚の画像と、文字が英語になった同じ 3 枚" width="760">

**Texts タブ**：ゲームが表示した文字の一覧。訳文はその場で編集でき、右に AI のボタンがあります。

<img src="docs/images/texts.png" alt="日本語の原文と英語の訳文が並ぶ Texts タブ" width="760">

**AI ですべて再翻訳**：テスト済みの 4 つのモデルから、ビデオカードに合うものをおすすめします。

<img src="docs/images/retranslate-ai.png" alt="4 つのモデルサイズが並ぶ「Retranslate everything with AI」の最初のステップ" width="760">

## 翻訳エンジンとダウンロードサイズ

- **Google 翻訳**：ダウンロード不要。ゲームの文字が Google に送られます。
- **Opus-MT（オフライン）**：言語の組み合わせごとに 1 モデル、それぞれ約 70〜155 MB。組み合わせは 5 つだけです：日本語・中国語・韓国語 → 英語、英語 → 日本語・中国語。
- **自分の PC の AI（Ollama）**：先に [Ollama](https://ollama.com) をインストールしてください。モデルは UETranslator がダウンロードします。テスト済みの 4 モデルはどれも Gemma 4 ベースです：
  - Extra light：ダウンロード 3.9 GB、ビデオメモリ（VRAM）約 2 GB
  - Light：ダウンロード 6.3 GB、VRAM 約 3.3 GB
  - Medium：ダウンロード 7 GB、VRAM 約 7.6 GB
  - Heavy：ダウンロード 12.7 GB、VRAM 約 13.3 GB

  ゲームも VRAM を使うので、プレイ中は小さいモデル、ゲームを閉じてからの再翻訳は大きいモデル、という使い方ができます。OpenAI 互換のサーバー（LM Studio、llama.cpp）も使えます。
- **画像の文字認識（OCR）**：原文の言語ごとに 19〜39 MB。画像の中の文字を翻訳するときだけ必要です。

Opus-MT と AI は自分の PC で動くので、文字が PC の外に出ることはありません。画像の文字認識も PC で動きますが、読み取った文字は選んだ翻訳エンジンに渡されます。

## インストール

Windows 10 か 11（64 ビット）と、Unreal Engine 4 か 5 で作られたゲームが必要です。UETranslator のウィンドウは Microsoft の [WebView2](https://developer.microsoft.com/microsoft-edge/webview2/) で表示され、ほとんどの PC には最初から入っています。入っていない場合は、UETranslator が起動時に知らせ、インストールするかブラウザーで使うかを選べます。

1. [Releases](../../releases) ページから最新版をダウンロードし、書き込める場所（ドキュメントなど。Program Files は不可）に展開します。設定、翻訳、モデルは `UETranslator.exe` の隣に保存されます。`UETranslator.exe` は `uetl-ui-files` フォルダーと同じ場所に置いてください。
2. `UETranslator.exe` を開き、**Add game** を押してゲームのフォルダーを選びます。
3. **Play translated** を押します。各画面が開いてから数秒で、文字が訳文で表示されます。

mod ローダーの UE4SS は UETranslator が自動でダウンロードします。ほかの mod の UE4SS がすでにゲームに入っていれば、それをそのまま使います。

## 既知の制限

- 画像の中の文字はスキャンキーを押したときだけ翻訳され、OCR の精度に左右されます。装飾の強いフォントは読み違えることがあり、訳文の位置が原文から少しずれることもあります。
- UI ウィジェットの外に描かれた文字（Canvas、マテリアル、動画）は拾えません。
- 実験的な言語は翻訳はできますが、まだゲーム内ではどれもテストしていません。
- Windows 専用です（UE4SS が Windows 専用のため）。

## ソースから実行

Python 3.9 以降（64 ビット）で：

```
pip install -r requirements.txt
pip install -r requirements-opus.txt     # 任意：オフライン翻訳の Opus-MT
pip install -r requirements-images.txt   # 任意：画像の中の文字
python uetl-ui.py
```

`build-exe.bat` で `release\UETranslator.exe` と `uetl-ui-files` フォルダーが作られます。Python 3.10（64 ビット）が必要で、[`vendor`](vendor/README.md) の小さなライブラリを使います。

## 謝辞

- [XUnity.AutoTranslator](https://github.com/bbepis/XUnity.AutoTranslator)。おかげでたくさんの日本語の Unity ゲームを遊ぶことができました。UETranslator は同じことを Unreal でやろうとしています。
- [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS)。mod をゲームに読み込んでくれます。
- [Opus-MT](https://github.com/Helsinki-NLP/Opus-MT)、[CTranslate2](https://github.com/OpenNMT/CTranslate2)、[RapidOCR](https://github.com/RapidAI/RapidOCR)、[Ollama](https://ollama.com)、[pywebview](https://github.com/r0x0r/pywebview)。

## ライセンス

UETranslator は [MIT ライセンス](LICENSE)で公開しています。`.exe` に含まれるライブラリのライセンスは `uetl-ui-files\THIRD-PARTY-NOTICES.txt` にあります。

モデルはこのプロジェクトには含まれません。各ユーザーが公開元から直接ダウンロードします。

- Opus-MT：Hugging Face の `gaudi` と `manancode` による CTranslate2 変換版で、元のモデルは [Helsinki-NLP](https://huggingface.co/Helsinki-NLP)。Apache-2.0。
- 画像の文字認識：RapidOCR と PaddleOCR のモデル。Apache-2.0。
- AI：テスト済みの 4 つの Ollama モデル（`hauhau-gemma4-e2b-aggressive:Q6_K_P`、`hf.co/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive:Q4_K_M`、`igorls/gemma-4-12B-it-qat-q4_0-unquantized-heretic:latest`、`:Q8_0`）は、それぞれのモデルページに書かれたライセンスに従います。

翻訳するのは自分が持っているゲームだけにし、個人で使う範囲にとどめてください。`translations.json`、書き出した CSV、翻訳した画像にはゲームの原文と元の画像が含まれるので、共有しないでください。
