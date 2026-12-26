<p align="center">
  <a href="README.md">English</a> · <a href="README.ja.md">日本語</a> · <b>简体中文</b>
</p>

<h1 align="center">UETranslator</h1>

<p align="center">
  <b>用你的语言玩虚幻引擎 4 和 5 的游戏：UETranslator 在你游玩时翻译游戏里的文字。</b>
</p>

<p align="center">
  <img src="docs/images/overview.png" alt="UETranslator 窗口，一个游戏已准备好翻译游玩" width="760">
</p>

UETranslator 会在游戏里放一个小 mod（[UE4SS](https://github.com/UE4SS-RE/RE-UE4SS) 加一个 Lua 脚本）。mod 读取游戏显示的每段文字，UETranslator 翻译它，几秒后 mod 把屏幕上的文字换成译文。每条译文都会保存，同样的文字只翻译一次。

> [!IMPORTANT]
> 只在单人游戏中使用 UETranslator。带反作弊的游戏可能拒绝带 mod 启动，或封禁账号。

## 功能

- **实时翻译**菜单、对话、按钮和列表，不需要解包游戏文件。
- **三种翻译器**：Google 翻译（在线、免费、无需账号）、Opus-MT（离线，用 CPU，速度相当快）和通过 [Ollama](https://ollama.com) 在你自己电脑上运行的 AI（离线，译文最自然，非常依赖 GPU）。
- **手动修改**：「文本」页列出每段文字和它的译文。改好一行，游戏里马上生效。
- **导出和导入**全部译文为 CSV 表格，可以用表格软件编辑后再导入。
- **图片里的文字**：画在贴图里的标题、招牌和按钮会被 OCR 识别、翻译并重新绘制。在游戏里打开那个画面，按扫描键（默认 F8，可以更改）。
- **用 AI 全部重新翻译**：先用快速的翻译器玩，之后关闭游戏，让更大的模型根据游戏自己的文字写出风格指南，再用本地 LLM 把全部文字重新翻译一遍。
- **多种语言**：从日语、中文、韩语或英语翻译成 10 种语言。使用 Google 或 AI 时，还可以在「工具」页打开另外 23 种（实验性）。
- **为玩家设计**：选择游戏文件夹，UETranslator 会装好一切，并创建「翻译模式游玩」快捷方式。「简单」模式只显示需要的内容，「高级」模式显示所有选项，程序界面本身有 9 种语言（含简体中文）。

## 截图

**图片里的文字**，在一个测试游戏中从日语翻译成英语：

<img src="docs/images/images-before-after.jpg" alt="三张带日文的图片，以及文字换成英文后的同样三张图片" width="760">

**「文本」页**：游戏显示过的每段文字，译文可以直接编辑，右侧是 AI 按钮：

<img src="docs/images/texts.png" alt="「文本」页，日文原文和英文译文" width="760">

**用 AI 全部重新翻译**：四个测试过的模型，并推荐适合你显卡的那个：

<img src="docs/images/retranslate-ai.png" alt="「用 AI 全部重新翻译」向导的第一步，有四种模型大小" width="760">

## 翻译器和下载大小

- **Google 翻译**：不需要下载。游戏文字会发送给 Google。
- **Opus-MT（离线）**：每个语言对一个模型，每个约 70 到 155 MB。只有五个语言对：日语、中文或韩语译成英语，以及英语译成日语或中文。
- **本机 AI（Ollama）**：先安装 [Ollama](https://ollama.com)，模型由 UETranslator 下载。四个测试过的模型都基于 Gemma 4：
  - 超轻：下载 3.9 GB，约占 2 GB 显存（VRAM）
  - 轻：下载 6.3 GB，约占 3.3 GB 显存
  - 中：下载 7 GB，约占 7.6 GB 显存
  - 重：下载 12.7 GB，约占 13.3 GB 显存

  游戏本身也要用显存，所以可以玩的时候用小模型，关闭游戏后再用大模型重新翻译。任何兼容 OpenAI 的服务器（LM Studio、llama.cpp）也可以用。
- **图片文字识别（OCR）**：每种原文语言 19 到 39 MB，只有翻译图片里的文字时才需要。

Opus-MT 和 AI 在你的电脑上运行，文字不会离开你的电脑。图片文字识别也在你的电脑上运行，识别出的文字会交给你选择的翻译器。

## 安装

需要 Windows 10 或 11（64 位），以及用虚幻引擎 4 或 5 制作的游戏。UETranslator 的窗口由微软的 [WebView2](https://developer.microsoft.com/microsoft-edge/webview2/) 显示，几乎所有电脑都已经有它。如果你的电脑没有，UETranslator 打开时会告诉你，并让你选择安装它或在浏览器中使用。

1. 从 [Releases](../../releases) 页面下载最新版本，解压到你有写入权限的文件夹（例如「文档」，不要放在 Program Files）。UETranslator 会把设置、译文和模型保存在 `UETranslator.exe` 旁边。`UETranslator.exe` 要和 `uetl-ui-files` 文件夹放在一起。
2. 打开 `UETranslator.exe`，点击「添加游戏」，选择游戏文件夹。
3. 点击「翻译模式游玩」。每个画面打开几秒后，文字就会显示为译文。

UETranslator 会自己下载 mod 加载器 UE4SS。如果游戏里已经有其他 mod 带来的 UE4SS，就直接使用那一份。

## 已知限制

- 图片里的文字只在按下扫描键时翻译，而且依赖 OCR：风格很强的字体可能识别错，新文字也可能和原文位置稍有偏差。
- 不在界面控件里的文字（Canvas、材质、视频）读取不到。
- 实验性语言可以翻译，但还没有一种在游戏里测试过。
- 只支持 Windows，因为 UE4SS 只支持 Windows。

## 从源代码运行

需要 Python 3.9 或更新版本（64 位）：

```
pip install -r requirements.txt
pip install -r requirements-opus.txt     # 可选：离线翻译器 Opus-MT
pip install -r requirements-images.txt   # 可选：图片里的文字
python uetl-ui.py
```

`build-exe.bat` 会生成 `release\UETranslator.exe` 和它的 `uetl-ui-files` 文件夹。它需要 Python 3.10（64 位），并使用 [`vendor`](vendor/README.md) 里的精简库。

## 致谢

- [XUnity.AutoTranslator](https://github.com/bbepis/XUnity.AutoTranslator)，让我们能玩到那么多日文 Unity 游戏。UETranslator 想为虚幻引擎做同样的事。
- [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS)，负责把 mod 加载进游戏。
- [Opus-MT](https://github.com/Helsinki-NLP/Opus-MT)、[CTranslate2](https://github.com/OpenNMT/CTranslate2)、[RapidOCR](https://github.com/RapidAI/RapidOCR)、[Ollama](https://ollama.com) 和 [pywebview](https://github.com/r0x0r/pywebview)。

## 许可证

UETranslator 以 [MIT 许可证](LICENSE)发布。`.exe` 中所含各个库的许可证在 `uetl-ui-files\THIRD-PARTY-NOTICES.txt`。

模型不属于本项目：每个用户都从模型发布的地方自行下载。

- Opus-MT：Hugging Face 上 `gaudi` 和 `manancode` 转换的 CTranslate2 版本，原模型来自 [Helsinki-NLP](https://huggingface.co/Helsinki-NLP)，采用 Apache-2.0。
- 图片文字识别：RapidOCR 和 PaddleOCR 的模型，采用 Apache-2.0。
- AI：四个测试过的 Ollama 模型（`hauhau-gemma4-e2b-aggressive:Q6_K_P`、`hf.co/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive:Q4_K_M`、`igorls/gemma-4-12B-it-qat-q4_0-unquantized-heretic:latest` 和 `:Q8_0`）以各自模型页面上写明的许可证为准。

只翻译你拥有的游戏，并且只供自己使用。`translations.json`、导出的 CSV 和翻译后的图片里含有游戏的原文和原图，请不要分享。
