# -*- mode: python ; coding: utf-8 -*-
# Build of UETranslator.exe (no console).  Run through build-exe.bat.
#
# Q6: one folder, not one file: dist\UETranslator\UETranslator.exe and, next to it, uetl-ui-files\ with the
# Python runtime, the DLLs and the data.  A one-file .exe unpacked ~100 MB to a temporary folder at
# every start (each "Play translated" too); this one starts from its folder.
#
# What goes in and why is explained in the comments below.  In short:
# the OCR (rapidocr + onnxruntime + OpenCV) and Opus-MT (ctranslate2 +
# sentencepiece) engines are bundled; their MODELS are not (downloaded on
# demand), and neither are pieces those libraries ship but uetl never uses.
import os
import re
import sys

from PyInstaller.utils.hooks import collect_all
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

sys.path.insert(0, SPECPATH)  # noqa: F821 - SPECPATH is given by PyInstaller
import uetl  # noqa: E402
from uetl import third_party  # noqa: E402

NAME = 'UETranslator'  # the .exe and its dist\ folder: dist\UETranslator\UETranslator.exe
CONTENTS = 'uetl-ui-files'  # the folder next to the .exe (build-exe.bat copies both)

datas = [
    ('uetl/gui/web', 'uetl/gui/web'),
    ('ue4ss/uetl_translator', 'ue4ss/uetl_translator'),
    ('vendor/MicrosoftEdgeWebview2Setup.exe', 'vendor'),  # for a PC without WebView2 (uetl/gui/webview2.py)
]
binaries = []
hiddenimports = ['clr']
for package in ('webview', 'ctranslate2', 'sentencepiece', 'rapidocr', 'onnxruntime', 'cv2'):
    package_datas, package_binaries, package_hidden = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

# Modules that collect_all or a library drags in but uetl never runs.
excludes = [
    'transformers', 'tokenizers', 'huggingface_hub', 'safetensors',  # Opus-MT uses sentencepiece
    'torch', 'tensorflow', 'flax', 'jax',
    'sympy', 'mpmath',  # onnxruntime's model tools, not inference
    'onnxruntime.transformers', 'onnxruntime.quantization', 'onnxruntime.tools',
    'google', 'flatbuffers', 'coloredlogs', 'humanfriendly', 'pyreadline3', 'readline',  # only those tools import them
    'ctranslate2.converters',  # to make a model
    'matplotlib', 'IPython', 'pytest',
    'tkinter', '_tkinter',  # Python's Tk; the window is pywebview
    'numpy.f2py', 'numpy.distutils', 'numpy.random',
    'PIL.AvifImagePlugin', 'PIL._avif',  # uetl never reads AVIF
    'setuptools', 'pkg_resources', '_distutils_hack', 'distutils', 'PyInstaller', 'pefile', 'pydoc_data',  # to build
]
hiddenimports = [name for name in hiddenimports
                 if not any(name == ex or name.startswith(ex + '.') for ex in excludes)]

# Files to drop by path (case-insensitive, '/' separators).
DROP = [
    r'opencv_videoio_ffmpeg[^/]*\.dll$',  # video I/O; the OCR only reads images (~31 MB)
    r'(^|/)rapidocr/models/[^/]+\.onnx$',  # rapidocr's default models; uetl downloads its own (~32 MB)
    r'(^|/)onnxruntime/(transformers|quantization|tools)/',  # model tooling sources (~2 MB)
    r'(^|/)onnxruntime/capi/onnxruntime\.dll$',  # for C++ programs; the Python module has it inside (~16 MB)
    r'(^|/)sentencepiece/package_data/',  # to train a model (~1 MB)
    r'(^|/)numpy/random/', r'(^|/)pil/_avif[^/]*\.pyd$',  # their modules are in excludes (~10 MB)
    r'(^|/)(ctranslate2|onnxruntime|sentencepiece|webview)/[^ ]*\.py$', r'\.pyi$',  # sources; the .exe has them compiled
]


def keep(entry):
    path = (entry[0] + ' ' + entry[1]).replace('\\', '/').lower()
    return not any(re.search(pattern, path) for pattern in DROP)


# Q6: the license of every package the .exe carries (and Python's), inside uetl-ui-files\.
notices = os.path.join(SPECPATH, 'build', 'THIRD-PARTY-NOTICES.txt')  # noqa: F821
os.makedirs(os.path.dirname(notices), exist_ok=True)
with open(notices, 'w', encoding='utf-8', newline='\n') as fh:
    fh.write(third_party.notices_text(exclude=excludes))
datas.append((notices, '.'))

# Q6: the version of the file (Properties > Details) is uetl.__version__.
numbers = tuple((int(part) for part in re.findall(r'\d+', uetl.__version__)[:4]))
numbers = numbers + (0,) * (4 - len(numbers))
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('ProductName', NAME),
            StringStruct('FileDescription', NAME + ' - Unreal Engine game translation'),
            StringStruct('FileVersion', uetl.__version__),
            StringStruct('ProductVersion', uetl.__version__),
            StringStruct('OriginalFilename', NAME + '.exe'),
            StringStruct('InternalName', NAME),
        ])]),
        VarFileInfo([VarStruct('Translation', [0x0409, 1200])]),
    ],
)

a = Analysis(
    ['uetl-ui.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
a.binaries = [entry for entry in a.binaries if keep(entry)]
a.datas = [entry for entry in a.datas if keep(entry)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # onedir: the binaries go to COLLECT
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # Q6: UPX-packed DLLs are slower to load and set off antivirus programs
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=version_info,
    contents_directory=CONTENTS,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=NAME,
)
