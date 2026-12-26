<p align="center">
  <b>English</b> · <a href="README.ja.md">日本語</a> · <a href="README.zh-CN.md">简体中文</a>
</p>

<h1 align="center">UETranslator</h1>

<p align="center">
  <b>Play Unreal Engine 4 and 5 games in your language: UETranslator translates the game's text while you play.</b>
</p>

<p align="center">
  <img src="docs/images/overview.png" alt="The UETranslator window, with a game ready to play translated" width="760">
</p>

UETranslator puts a small mod into the game ([UE4SS](https://github.com/UE4SS-RE/RE-UE4SS) and a Lua script). The mod
picks up each text the game shows, UETranslator translates it, and the mod swaps it on screen a few seconds later.
Every translation is saved, so the same text is translated only once.

> [!IMPORTANT]
> Use UETranslator only with single-player games. Games with anti-cheat may refuse to start with a mod, or ban the
> account.

## Features

- **Real-time translation** of menus, dialogue, buttons and lists, with no game files to unpack.
- **Three translators**: Google Translate (online, free, no account), Opus-MT (offline, on the CPU, quite fast) and an AI on your
  own PC through [Ollama](https://ollama.com) (offline, the most natural, heavy GPU dependent).
- **Manual editing**: the Texts tab lists every text with its translation. Fix a line and the change reaches the game
  right away.
- **Export and import** all the translations as a CSV spreadsheet, to edit them in a spreadsheet program and load
  them back.
- **Text inside images**: titles, signs and buttons drawn into textures are read with OCR, translated and painted
  back. Open the screen in the game and press the scan key (F8 by default, and you can change it).
- **Retranslate everything with AI**: after playing with a fast translator, close the game and let a bigger model
  write a style guide from the game's own text, then translate it all again with an LLM locally.
- **Many languages**: from Japanese, Chinese, Korean or English into 10 languages. With Google or the AI, 23 more can
  be turned on in the Tools tab (experimental).
- **Made for players**: pick the game's folder and UETranslator installs everything, then creates a "Play translated"
  shortcut. A Simple mode shows only what you need, an Advanced mode shows every option, and the app itself comes in
  9 languages.

## Screenshots

**Text inside images**, translated from Japanese into English in a test game:

<img src="docs/images/images-before-after.jpg" alt="Three pictures with Japanese text, and the same pictures with the text in English" width="760">

**The Texts tab**: every text the game showed, with an editable translation and the AI button on the right:

<img src="docs/images/texts.png" alt="The Texts tab, with Japanese originals and English translations" width="760">

**Retranslate everything with AI**: four tested models, and the one that fits your video card is recommended:

<img src="docs/images/retranslate-ai.png" alt="The first step of the Retranslate everything with AI wizard, with four model sizes" width="760">

## Translators and download sizes

- **Google Translate**: nothing to download. The game's text is sent to Google.
- **Opus-MT (offline)**: one model per language pair, about 70 to 155 MB each. There are only five pairs: Japanese, Chinese
  or Korean into English, and English into Japanese or Chinese.
- **AI on your PC (Ollama)**: install [Ollama](https://ollama.com) first, and UETranslator downloads the model. The
  four tested models are built on Gemma 4:
  - Extra light: 3.9 GB download, about 2 GB of video memory (VRAM)
  - Light: 6.3 GB download, about 3.3 GB of VRAM
  - Medium: 7 GB download, about 7.6 GB of VRAM
  - Heavy: 12.7 GB download, about 13.3 GB of VRAM

  The game needs VRAM too, so you can play with a small model and retranslate with a bigger one once the game is
  closed. Any OpenAI-compatible server (LM Studio, llama.cpp) works as well.
- **Image reader (OCR)**: 19 to 39 MB per source language, needed only for text inside images.

Opus-MT and the AI run on your PC, so the text never leaves it. The image reader runs on your PC too, and the text it
reads goes to the translator you chose.

## Installing

You need Windows 10 or 11 (64-bit) and a game made with Unreal Engine 4 or 5. The window of UETranslator is drawn by
Microsoft's [WebView2](https://developer.microsoft.com/microsoft-edge/webview2/), which nearly every PC already has. If
yours does not, UETranslator tells you when it opens and offers to install it or to work in your browser.

1. Download the latest version from the [Releases](../../releases) page and unzip it to a folder you can write
   to, such as Documents (not Program Files): UETranslator keeps its settings, translations and models next to
   `UETranslator.exe`. Keep `UETranslator.exe` next to the `uetl-ui-files` folder.
2. Open `UETranslator.exe`, click **Add game** and pick the game's folder.
3. Click **Play translated**. Texts show up translated a few seconds after each screen opens.

UETranslator downloads UE4SS, the mod loader, on its own. If the game already has UE4SS from another mod, that copy is
used.

## Known limitations

- Text inside images is translated only when you press the scan key, and it depends on OCR: very stylized fonts can be
  misread, and the new text can sit a little off the original.
- Text drawn outside the UI widgets (Canvas, materials, videos) is not picked up.
- The experimental languages translate, but none of them has been tested inside a game yet.
- Windows only, because UE4SS is.

## Running from source

With Python 3.9 or newer (64-bit):

```
pip install -r requirements.txt
pip install -r requirements-opus.txt     # optional: the offline Opus-MT translator
pip install -r requirements-images.txt   # optional: text inside images
python uetl-ui.py
```

`build-exe.bat` builds `release\UETranslator.exe` and its `uetl-ui-files` folder. It needs Python 3.10 (64-bit) and uses
the small libraries of [`vendor`](vendor/README.md).

## Thanks

- [XUnity.AutoTranslator](https://github.com/bbepis/XUnity.AutoTranslator), which made it possible to play so many
  Japanese Unity games. UETranslator tries to do the same for Unreal.
- [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS), which loads the mod into the game.
- [Opus-MT](https://github.com/Helsinki-NLP/Opus-MT), [CTranslate2](https://github.com/OpenNMT/CTranslate2),
  [RapidOCR](https://github.com/RapidAI/RapidOCR), [Ollama](https://ollama.com) and
  [pywebview](https://github.com/r0x0r/pywebview).

## License

UETranslator is released under the [MIT License](LICENSE). The licenses of the libraries inside the `.exe` are in
`uetl-ui-files\THIRD-PARTY-NOTICES.txt`.

The models are not part of this project: each user downloads them from where they are published.

- Opus-MT: the CTranslate2 conversions by `gaudi` and `manancode` on Hugging Face, of the
  [Helsinki-NLP](https://huggingface.co/Helsinki-NLP) models, under Apache-2.0.
- Image reader: the RapidOCR and PaddleOCR models, under Apache-2.0.
- AI: the four tested Ollama models (`hauhau-gemma4-e2b-aggressive:Q6_K_P`, `hf.co/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive:Q4_K_M`, `igorls/gemma-4-12B-it-qat-q4_0-unquantized-heretic:latest` and `:Q8_0`) keep the license written on each
  model's page.

Translate only games you own, for your own use. `translations.json`, the CSV export and the translated images hold
the game's original text and pictures, so do not share them.
