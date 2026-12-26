# vendor

What goes into `UETranslator.exe` and is not on PyPI: three libraries compiled with only what UETranslator uses, and
Microsoft's installer of WebView2.

## The small libraries

Same versions as on PyPI, for Python 3.10 (64-bit). The `+uetl1` at the end of the version tells them apart, and
`requirements-lock.txt` asks for them, so the tests and the `.exe` run with the same files.

| Library | Installed, PyPI | Installed, here | Left out |
|---|---|---|---|
| OpenCV 5.0.0.93 | 117 MB | 25 MB | video, neural networks, Intel IPP, image formats UETranslator never reads |
| CTranslate2 4.9.0 | 64 MB | 26 MB | NVIDIA code and Intel MKL; oneDNN does the work, as it does on AMD processors in the PyPI build |
| numpy 2.2.6 | 43 MB | 24 MB | OpenBLAS, which multiplies large matrices |

Compared with the ones on PyPI:

- 48 pictures: the same 162 lines read, in the same places. Of the 30 redrawn pictures 25 are identical, and in the
  other 5 no color changes by more than 1 in 255.
- 64 lines through the offline translator: the same text.
- On an Intel processor the offline translator takes about a third longer per line (62 ms instead of 45 ms). On AMD the
  one on PyPI already works this way.

### Building them again

```
.venv\Scripts\python.exe vendor\build_wheels.py
.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
```

The top of [`build_wheels.py`](build_wheels.py) says what it needs. For a new version, change the numbers there, build,
delete the old wheel, install the new one, and write the lock again:

```
.venv\Scripts\python.exe -m uetl.third_party lock requirements-lock.txt
```

Then run the tests, `build-exe.bat` and `UETranslator.exe selftest`.

### Going back to the ones on PyPI

```
.venv\Scripts\python.exe -m pip install numpy==2.2.6 opencv-python-headless==5.0.0.93 ctranslate2==4.9.0
.venv\Scripts\python.exe -m uetl.third_party lock requirements-lock.txt
```

and delete the wheels. The program grows by about 115 MB.

## MicrosoftEdgeWebview2Setup.exe

Microsoft's installer of the WebView2 Runtime (the "Evergreen Bootstrapper"), as downloaded from
<https://go.microsoft.com/fwlink/p/?LinkId=2124703>. UETranslator runs it only when the PC has no WebView2 and the
player asks for it ([`uetl/gui/webview2.py`](../uetl/gui/webview2.py)). It downloads the current version of WebView2, so
this file rarely needs to be replaced. Microsoft [allows shipping it with an app](https://learn.microsoft.com/microsoft-edge/webview2/concepts/distribution).

To check that it is Microsoft's, this must answer `Valid` and `Microsoft Corporation`:

```
Get-AuthenticodeSignature vendor\MicrosoftEdgeWebview2Setup.exe | Format-List Status, SignerCertificate
```
