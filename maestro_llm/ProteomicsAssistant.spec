# -*- mode: python ; coding: utf-8 -*-
# onedir build: the app's files sit unpacked inside the .app (no extraction to a temp folder
# on every launch). Run `python3 scripts/prepare_bundle_assets.py` first: it fills resources/models
# and resources/sample_data, which are bundled below.
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

datas = [
    ('resources/models', 'models'),  # SpeCollate + ProteoRift weights (bundled_assets.py)
    ('resources/sample_data', 'sample_data'),  # built-in sample dataset
]
binaries = []
# Every module of the app's own package (src/proteomics_assistant). Listed from the files rather
# than with collect_all, which would have to import the package while the spec is read.
_src = Path(SPECPATH) / 'src'
hiddenimports = sorted(
    '.'.join(p.relative_to(_src).with_suffix('').parts).removesuffix('.__init__')
    for p in (_src / 'proteomics_assistant').rglob('*.py')
    if p.name != '__main__.py'
)
tmp_ret = collect_all('specollate')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# torch: PyInstaller's own hook collects it; collect_all would also add torch/include (C++ headers).
tmp_ret = collect_all('huggingface_hub')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('ollama')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('proteorift')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('matplotlib')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['run.py'],
    pathex=['src'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={'matplotlib': {'backends': ['QtAgg', 'Agg']}},
    runtime_hooks=[],
    # IPython/wandb are imported only by ProteoRift/SpeCollate training and notebook modules the app never loads.
    # tkinter: the UI is PyQt6 and matplotlib only gets QtAgg/Agg, so Tcl/Tk would be dead weight.
    excludes=['PyQt5', 'PySide2', 'PySide6', 'nltk', 'IPython', 'wandb', 'tkinter'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ProteomicsAssistant',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch='arm64',  # torch has no x86_64 macOS wheels; Intel Macs are not supported
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='ProteomicsAssistant',
)
app = BUNDLE(
    coll,
    name='ProteomicsAssistant.app',
    icon=None,
    bundle_identifier='edu.fiu.pcdslab.proteomicsassistant',
    info_plist={
        'CFBundleName': 'Proteomics Assistant SaeedLab',  # Dock and menu bar
        'CFBundleDisplayName': 'Proteomics Assistant SaeedLab',
        'CFBundleShortVersionString': '1.0.0',
        'CFBundleVersion': '1.0.0',
        'LSMinimumSystemVersion': '14.0',  # numpy/scipy wheels and the downloaded Ollama need 14.0
        'NSHighResolutionCapable': True,
    },
)
