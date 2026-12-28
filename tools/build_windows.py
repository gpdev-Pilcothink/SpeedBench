"""Build the Windows x64 console application in an isolated, temporary work tree."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import os
import sysconfig
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def notices():
    python_license = Path(sys.base_prefix, "LICENSE.txt").read_text(encoding="utf-8")
    if "Version 2.0, January 2004" not in python_license:
        raise ValueError("The Python distribution must include the Apache 2.0 license text.")
    sections = [
        "SpeedBench | Third-party notices",
        "Hugging Face Tokenizers " + importlib.metadata.version("tokenizers")
        + " | Apache License 2.0 (full text included below)\n"
          "https://github.com/huggingface/tokenizers/blob/main/LICENSE",
        "arro3-io " + importlib.metadata.version("arro3-io") + " and arro3-core "
        + importlib.metadata.version("arro3-core")
        + " | Apache License 2.0 (full text included below)\nhttps://github.com/kylebarron/arro3",
        "OpenAI tiktoken " + importlib.metadata.version("tiktoken")
        + " and o200k_base encoding data | https://github.com/openai/tiktoken\n"
        + (ROOT / "speedbench" / "encodings" / "tiktoken-LICENSE.txt").read_text(encoding="utf-8"),
        "Python " + sys.version.split()[0] + "\n" + python_license,
    ]
    for package in ("PyInstaller", "Pillow", "attrs", "jsonschema", "jsonschema-specifications",
                    "referencing", "rpds-py", "typing-extensions", "regex", "requests", "certifi",
                    "charset_normalizer", "idna", "urllib3"):
        dist = importlib.metadata.distribution(package)
        docs = [p for p in dist.files if p.name.upper().startswith(("LICENSE", "COPYING", "NOTICE"))]
        if not docs:
            raise ValueError(f"No license found for {package}")
        sections.append(package + " " + dist.version)
        sections.extend(Path(p.locate()).read_text(encoding="utf-8") for p in docs)
    for path in sorted((ROOT / "speedbench" / "fonts").glob("*-OFL.txt")):
        sections.append(path.name + "\n" + path.read_text(encoding="utf-8"))
    sections.append((ROOT / "speedbench" / "quality" / "NOTICES.txt").read_text(encoding="utf-8"))
    runtime = importlib.metadata.distribution("pydantic-monty-runtime")
    license_path = next(p.locate() for p in runtime.files if p.name == "LICENSE")
    sections.append("Pydantic Monty (client and worker) " + runtime.version + "\n"
                    + Path(license_path).read_text(encoding="utf-8"))
    return "\n\n".join(sections)


def version_resource(version):
    values = tuple(int(piece) for piece in version.split(".")[:3]) + (0,)
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={values}, prodvers={values}, mask=0x3f, flags=0,
                    OS=0x40004, fileType=1, subtype=0, date=(0,0)),
  kids=[StringFileInfo([StringTable('040904b0', [
    StringStruct('FileDescription', 'SpeedBench terminal benchmark'),
    StringStruct('FileVersion', '{version}'),
    StringStruct('InternalName', 'SpeedBench'),
    StringStruct('OriginalFilename', 'SpeedBench.exe'),
    StringStruct('ProductName', 'SpeedBench'),
    StringStruct('ProductVersion', '{version}')
  ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])
"""


def main():
    if sys.platform != "win32" or sys.maxsize <= 2 ** 32:
        raise SystemExit("Build with 64-bit Python on Windows.")
    import PyInstaller.__main__
    from PIL import Image, ImageDraw

    sys.path.insert(0, str(ROOT))
    from speedbench import __version__
    from speedbench.quality import LEVELS, PACK_HASHES
    from speedbench.quality.bank import Bank

    monty = Path(sysconfig.get_path("scripts")) / "monty.exe"
    if not monty.is_file() or importlib.metadata.version("pydantic-monty") != "1.7.0":
        raise SystemExit("Install pydantic-monty 1.7.0 for Quality.")
    packs = []
    for version in PACK_HASHES:
        with Bank(version=version) as bank:
            if sum(1 for _ in bank.items("extreme")) != LEVELS["extreme"]:
                raise SystemExit(f"Incomplete Quality bank v{version}")
            packs.extend(["--add-data", str(bank.path) + ":speedbench/quality"])

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="directory for the EXE and SHA-256")
    output = parser.parse_args().out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build, prefix="package-") as folder:
        work = Path(folder)
        os.environ["PYINSTALLER_CONFIG_DIR"] = str(work / "config")
        (work / "THIRD_PARTY_NOTICES.txt").write_text(notices(), encoding="utf-8")
        (work / "version.txt").write_text(version_resource(__version__), encoding="utf-8")
        # Same three strokes as the report wordmark.
        icon = Image.new("RGBA", (256, 256))
        draw = ImageDraw.Draw(icon)
        draw.rounded_rectangle((0, 0, 255, 255), radius=48, fill="#101012")
        for x in (20, 84, 148):
            draw.polygon([(x, 184), (x + 48, 72), (x + 88, 72), (x + 40, 184)], fill="white")
        icon.save(work / "speedbench.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
        entry = work / "portable.py"
        entry.write_text(
            "from pathlib import Path\nimport sys\nfrom speedbench.cli import main\n"
            "if sys.argv[1:] == ['--licenses']:\n"
            "    sys.stdout.reconfigure(errors='replace')\n"
            "    print(Path(__file__).with_name('THIRD_PARTY_NOTICES.txt').read_text(encoding='utf-8'))\n"
            "else:\n"
            "    raise SystemExit(main())\n", encoding="utf-8")
        PyInstaller.__main__.run([
            "--onefile", "--console", "--noupx", "--name", "SpeedBench", "--log-level", "WARN",
            "--icon", str(work / "speedbench.ico"), "--version-file", str(work / "version.txt"),
            "--distpath", str(work / "output"), "--workpath", str(work / "work"), "--specpath", str(work),
            "--paths", str(ROOT), "--collect-data", "jsonschema_specifications",
            # The native Parquet reader imports its array module dynamically.
            "--hidden-import", "arro3.core",
            # The embedded runtime imports its worker locator from native bindings.
            "--hidden-import", "pydantic_monty._binary",
            "--add-data", str(ROOT / "speedbench" / "encodings") + ":speedbench/encodings",
            "--add-data", str(ROOT / "speedbench" / "fonts") + ":speedbench/fonts",
            *packs,
            "--add-binary", str(monty) + ":speedbench/quality",
            "--add-data", str(work / "THIRD_PARTY_NOTICES.txt") + ":.",
            "--exclude-module", "huggingface_hub", "--exclude-module", "tkinter",
            "--exclude-module", "pip", "--exclude-module", "pytest",
            str(entry),
        ])
        path = output / "SpeedBench.exe"
        (work / "output" / path.name).replace(path)
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    (output / "SpeedBench.exe.sha256").write_text(f"{checksum}  {path.name}\n", encoding="ascii")
    print(f"Built {path.name} v{__version__}  {path.stat().st_size:,} bytes  SHA-256 {checksum}")


if __name__ == "__main__":
    main()
