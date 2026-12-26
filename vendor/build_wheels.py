"""Build the small wheels of this folder: numpy, OpenCV and CTranslate2 with only what uetl uses.

The wheels on PyPI carry code uetl never runs (GPU code, video, neural networks, a large matrix library), and all
of it went into the download of UETranslator. These are the same versions compiled with less; their version ends
in ``+uetl1`` and ``requirements-lock.txt`` asks for them. README.md says what was left out and what was checked.

    .venv\\Scripts\\python.exe vendor\\build_wheels.py [--work FOLDER] [numpy] [opencv] [ctranslate2]

With no names it builds the three. Needs Python 3.10 (the one of the .venv), git, the internet and Visual Studio 2022
Build Tools with C++ and CMake; takes a few minutes and about 3 GB in the work folder (``build\\vendor``, ignored by
git), which can be deleted afterwards. After it: ``pip install -r requirements-lock.txt``, the tests, a build and
``UETranslator.exe selftest``.
"""
from __future__ import annotations

import argparse
import base64
import csv
import fnmatch
import glob
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
LABEL = "+uetl1"  # raise the number when the same version is compiled in another way

NUMPY = "2.2.6"
OPENCV = "5.0.0"
OPENCV_WHEEL = "5.0.0.93"  # the PyPI package of that OpenCV: its Python files are used as they are
CTRANSLATE2 = "4.9.0"
CTRANSLATE2_COMMIT = "a22ba1c63ee35d1a0d25db149aa2a66d36a6a732"
ONEDNN = "3.1.1"
INTEL_OPENMP = "2026.3.0"  # only its .lib, to link with the libiomp5md.dll the PyPI wheel brings

SOURCES = {
    f"opencv-{OPENCV}.tar.gz": (
        f"https://github.com/opencv/opencv/archive/refs/tags/{OPENCV}.tar.gz",
        "b0528f5a1d379d59d4701cb28c36e22214cc51cf64594e5b56f2d3e6c0233095"),
    f"oneDNN-{ONEDNN}.tar.gz": (
        f"https://github.com/oneapi-src/oneDNN/archive/refs/tags/v{ONEDNN}.tar.gz",
        "d1cd58f57b2308d362a9bc474acbc21524cb879cf5d8779b460c718f0fac82d6"),
}

OPENCV_OPTIONS = (
    ["-DBUILD_LIST=core,geometry,imgproc,imgcodecs,photo,python3", "-DBUILD_SHARED_LIBS=OFF",
     "-DBUILD_WITH_STATIC_CRT=OFF", "-DBUILD_opencv_python3=ON", "-DPYTHON3_LIMITED_API=ON",
     "-DWITH_PNG=ON", "-DWITH_JPEG=ON", "-DWITH_IMGCODEC_HDR=ON", "-DBUILD_ZLIB=ON"]
    + [f"-DWITH_{name}=OFF" for name in (
        "IPP", "OPENCL", "DIRECTX", "ITT", "PROTOBUF", "ADE", "FLATBUFFERS", "FFMPEG", "MSMF", "DSHOW", "WIN32UI",
        "GSTREAMER", "LAPACK", "EIGEN", "VTK", "TIFF", "WEBP", "OPENJPEG", "JASPER", "OPENEXR", "AVIF", "JPEGXL",
        "GDAL", "IMGCODEC_GIF")]
    + [f"-D{name}=OFF" for name in (
        "BUILD_TESTS", "BUILD_PERF_TESTS", "BUILD_EXAMPLES", "BUILD_opencv_apps", "BUILD_DOCS", "BUILD_JAVA",
        "BUILD_opencv_js", "OPENCV_GENERATE_SETUPVARS")]
)


def run(command: list[str], log: str | None = None, **options) -> None:
    """Run a step at low priority, with its output in ``log``; stop here with the end of it when it fails."""
    print("  >", " ".join(command[:3]), "...", flush=True)
    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                          creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0), **options)
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(done.stdout)
    if done.returncode:
        raise SystemExit(f"failed ({done.returncode}): {' '.join(command)}\n{done.stdout[-3000:]}")


def visual_studio() -> tuple[dict, str, str]:
    """The environment of the 64-bit compiler, and the CMake and Ninja that come with it."""
    vswhere = os.path.join(os.environ["ProgramFiles(x86)"], "Microsoft Visual Studio", "Installer", "vswhere.exe")
    root = subprocess.run([vswhere, "-latest", "-products", "*", "-property", "installationPath", "-requires",
                           "Microsoft.VisualStudio.Component.VC.Tools.x86.x64"],
                          capture_output=True, text=True, check=True).stdout.strip()
    if not root:
        raise SystemExit("Visual Studio 2022 Build Tools with C++ not found")
    vcvars = os.path.join(root, "VC", "Auxiliary", "Build", "vcvars64.bat")
    listing = subprocess.run(f'cmd /d /s /c ""{vcvars}" >nul && set"', capture_output=True, text=True,
                             errors="replace", check=True).stdout
    env = dict(line.split("=", 1) for line in listing.splitlines() if "=" in line[1:])
    cmake = os.path.join(root, "Common7", "IDE", "CommonExtensions", "Microsoft", "CMake")
    return env, os.path.join(cmake, "CMake", "bin", "cmake.exe"), os.path.join(cmake, "Ninja", "ninja.exe")


def cmake_build(source: str, folder: str, options: list[str], target: str = "all") -> None:
    env, cmake, ninja = visual_studio()
    log = folder + ".log"
    run([cmake, "-S", source, "-B", folder, "-G", "Ninja", f"-DCMAKE_MAKE_PROGRAM={ninja}",
         "-DCMAKE_BUILD_TYPE=Release", *options], log, env=env)
    run([ninja, "-C", folder, target], log, env=env)


def source_of(name: str, work: str) -> str:
    """Download (checked) and unpack one of SOURCES; the folder it makes."""
    url, sha256 = SOURCES[name]
    archive = os.path.join(work, name)
    if not os.path.isfile(archive):
        print("  downloading", url, flush=True)
        urllib.request.urlretrieve(url, archive)
    with open(archive, "rb") as fh:
        if hashlib.sha256(fh.read()).hexdigest() != sha256:
            raise SystemExit(f"{archive} is not the file this script knows: delete it and try again")
    folder = os.path.join(work, name[:-len(".tar.gz")])
    if not os.path.isdir(folder):
        with tarfile.open(archive) as tar:
            tar.extractall(work)  # the hash above says it is the file we know
    return folder


def pypi_wheel(requirement: str, work: str) -> str:
    folder = os.path.join(work, "pypi-" + re.sub(r"\W+", "-", requirement))
    if not glob.glob(os.path.join(folder, "*.whl")):
        run([sys.executable, "-m", "pip", "download", "--no-deps", "--only-binary", ":all:", "-d", folder,
             "--index-url", "https://pypi.org/simple", requirement])
    return glob.glob(os.path.join(folder, "*.whl"))[0]


def without_folders(data: bytes, work: str) -> bytes:
    """``data`` without the folders of this PC, one of them with the name of the person: compilers write the path of
    each source into its error messages.

    As many underscores take the place of each one: nothing inside a compiled file may move.
    """
    folders = {work, sys.prefix, tempfile.gettempdir(), os.path.expanduser("~")}
    names = [folder.replace("\\", slash) for folder in sorted(folders, key=len, reverse=True)
             for slash in ("\\", "/", "\\\\")]
    pattern = b"|".join(re.escape(name.encode()) for name in names)
    return re.sub(pattern, lambda found: b"_" * len(found[0]), data, flags=re.IGNORECASE)


def repack(wheel: str, work: str, replace: dict[str, str] | None = None, drop: tuple[str, ...] = (),
           licenses: dict[str, str] | None = None) -> str:
    """Write ``wheel`` here with LABEL in its version, some files replaced or left out and licenses added."""
    replace, licenses = dict(replace or {}), licenses or {}
    package, version, tags = os.path.basename(wheel)[:-len(".whl")].split("-", 2)
    old, new = f"{package}-{version}.dist-info/", f"{package}-{version}{LABEL}.dist-info/"
    target = os.path.join(HERE, f"{package}-{version}{LABEL}-{tags}.whl")
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(wheel) as source:
        for name in source.namelist():
            if name.endswith("/") or name == old + "RECORD" or any(fnmatch.fnmatch(name, p) for p in drop):
                continue
            data = source.read(name)
            if name in replace:
                with open(replace.pop(name), "rb") as fh:
                    data = fh.read()
            if name == old + "METADATA":
                data, changed = re.subn(rb"(?m)^Version: .*?(\r?)$", f"Version: {version}{LABEL}".encode() + rb"\1",
                                        data, count=1)
                if not changed:
                    raise SystemExit(f"no version in the METADATA of {wheel}")
            files[new + name[len(old):] if name.startswith(old) else name] = without_folders(data, work)
    if replace:
        raise SystemExit(f"not in {wheel}: {sorted(replace)}")
    for name, path in licenses.items():
        with open(path, "rb") as fh:
            files[new + name] = fh.read()
    record = io.StringIO()
    rows = csv.writer(record, lineterminator="\n")
    for name, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.writerow([name, f"sha256={digest}", len(data)])
    rows.writerow([new + "RECORD", "", ""])
    files[new + "RECORD"] = record.getvalue().encode()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as out:
        for name, data in files.items():
            out.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED, 9)
    print(f"[ok] {os.path.basename(target)}: {os.path.getsize(target) / 1e6:.1f} MB "
          f"({os.path.getsize(wheel) / 1e6:.1f} MB before)", flush=True)
    return target


def build_numpy(work: str) -> None:
    """numpy without OpenBLAS (20 MB): uetl multiplies no large matrices, and numpy has small routines of its own."""
    folder = os.path.join(work, "numpy")
    shutil.rmtree(folder, ignore_errors=True)
    env, _cmake, _ninja = visual_studio()
    settings = [f"--config-settings=setup-args=-D{option}" for option in ("allow-noblas=true", "blas=none", "lapack=none")]
    run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-cache-dir", "--no-binary", "numpy", *settings,
         "-w", folder, "--index-url", "https://pypi.org/simple", f"numpy=={NUMPY}"], folder + ".log", env=env)
    repack(glob.glob(os.path.join(folder, "numpy-*.whl"))[0], work)


def build_opencv(work: str) -> None:
    """OpenCV with the modules the OCR and the image pipeline call: no neural networks, video or Intel IPP."""
    source = source_of(f"opencv-{OPENCV}.tar.gz", work)
    folder = os.path.join(work, "opencv")
    cmake_build(source, folder, [*OPENCV_OPTIONS, f"-DPYTHON3_EXECUTABLE={sys.executable}"])
    repack(pypi_wheel(f"opencv-python-headless=={OPENCV_WHEEL}", work), work,
           replace={"cv2/cv2.pyd": os.path.join(folder, "lib", "python3", "cv2.pyd")},
           drop=("cv2/opencv_videoio_ffmpeg*.dll",))


def build_ctranslate2(work: str) -> None:
    """CTranslate2 for the processor only, with oneDNN: no NVIDIA code, no Intel MKL.

    oneDNN is what the PyPI build uses on AMD processors; it gives the same translations as MKL.
    """
    source = os.path.join(work, "CTranslate2")
    if not os.path.isdir(source):
        run(["git", "clone", "--quiet", "--depth", "1", "--branch", f"v{CTRANSLATE2}",
             "https://github.com/OpenNMT/CTranslate2", source])
    head = subprocess.run(["git", "-C", source, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    if head.stdout.strip() != CTRANSLATE2_COMMIT:
        raise SystemExit(f"v{CTRANSLATE2} of CTranslate2 is no longer the commit this script knows")
    run(["git", "-C", source, "submodule", "--quiet", "update", "--init", "--depth", "1",
         "third_party/spdlog", "third_party/cpu_features"])
    onednn, installed = source_of(f"oneDNN-{ONEDNN}.tar.gz", work), os.path.join(work, "onednn-installed")
    cmake_build(onednn, os.path.join(work, "onednn"), [
        "-DONEDNN_LIBRARY_TYPE=STATIC", "-DONEDNN_BUILD_EXAMPLES=OFF", "-DONEDNN_BUILD_TESTS=OFF",
        "-DONEDNN_BUILD_GRAPH=OFF", "-DONEDNN_ENABLE_WORKLOAD=INFERENCE",
        "-DONEDNN_ENABLE_PRIMITIVE=CONVOLUTION;REORDER", f"-DCMAKE_INSTALL_PREFIX={installed}"], target="install")
    openmp = os.path.join(work, "libiomp5md.lib")
    with zipfile.ZipFile(pypi_wheel(f"intel-openmp=={INTEL_OPENMP}", work)) as wheel, open(openmp, "wb") as out:
        out.write(wheel.read(next(n for n in wheel.namelist() if n.lower().endswith("/libiomp5md.lib"))))
    folder = os.path.join(work, "ctranslate2")
    cmake_build(source, folder, [
        "-DCMAKE_POLICY_VERSION_MINIMUM=3.5", "-DWITH_MKL=OFF", "-DWITH_RUY=OFF", "-DWITH_DNNL=ON",
        "-DOPENMP_RUNTIME=INTEL", f"-DIOMP5_LIBRARY={openmp}", f"-DDNNL_INCLUDE_DIR={installed}\\include",
        f"-DDNNL_LIBRARY={installed}\\lib\\dnnl.lib", "-DENABLE_CPU_DISPATCH=ON", "-DBUILD_CLI=OFF", "-DBUILD_TESTS=OFF"])
    third_party = os.path.join(source, "third_party")
    repack(pypi_wheel(f"ctranslate2=={CTRANSLATE2}", work), work,
           replace={"ctranslate2/ctranslate2.dll": os.path.join(folder, "ctranslate2.dll")},
           drop=("ctranslate2/cudnn*.dll",),
           licenses={"LICENSE-CTranslate2.txt": os.path.join(source, "LICENSE"),
                     "LICENSE-oneDNN.txt": os.path.join(onednn, "LICENSE"),
                     "LICENSE-spdlog.txt": os.path.join(third_party, "spdlog", "LICENSE"),
                     "LICENSE-cpu_features.txt": os.path.join(third_party, "cpu_features", "LICENSE")})


BUILDERS = {"numpy": build_numpy, "opencv": build_opencv, "ctranslate2": build_ctranslate2}


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the small wheels of vendor\\ (see the top of this file).")
    parser.add_argument("names", nargs="*", metavar="name", help="numpy, opencv, ctranslate2 (default: all)")
    parser.add_argument("--work", default=os.path.join(os.path.dirname(HERE), "build", "vendor"))
    args = parser.parse_args()
    if unknown := set(args.names) - set(BUILDERS):
        parser.error(f"unknown: {', '.join(sorted(unknown))}")
    if sys.version_info[:2] != (3, 10):
        parser.error("use Python 3.10, the version UETranslator.exe is built with")
    work = os.path.abspath(args.work)
    os.makedirs(work, exist_ok=True)
    for name in args.names or BUILDERS:
        print(f"== {name}", flush=True)
        BUILDERS[name](work)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
