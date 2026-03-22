# minecraft_guessr.spec
#
# HOW TO BUILD:
#   pip install pyinstaller
#   python -m PyInstaller sant_guessr.spec
#
# Output: dist/SantoriaGuessr.exe
#
# NOTE:
#   - images/   is bundled into the exe
#   - icon.ico  is bundled into the exe
#   - tile_cache/ is NOT bundled — tiles download automatically on first run
#     into %APPDATA%\santguessr\tile_cache\ and refresh every 3 days

import os

datas = []

if os.path.isdir("images"):
    datas.append(("images", "images"))
    n = sum(len(fs) for _, _, fs in os.walk("images"))
    print(f"[spec] bundling images/ ({n} files)")
else:
    print("[spec] WARNING: images/ not found!")

if os.path.exists("icon.ico"):
    datas.append(("icon.ico", "."))
    print("[spec] bundling icon.ico")
else:
    print("[spec] WARNING: icon.ico not found!")

a = Analysis(
    ["sant_guessr.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=["PIL", "PIL.Image", "PIL.ImageDraw", "numpy", "pygame", "requests"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SantoriaGuessr",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    icon="icon.ico",
    onefile=True,
)
