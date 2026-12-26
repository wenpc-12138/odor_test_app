# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all

datas = [
    ('templates', 'templates'),
    ('static', 'static'),
    ('fonts', 'fonts'),
    ('factory_icon.ico', '.'),
    ('app.py', '.'),
    ('models.py', '.'),
    ('db_manager.py', '.'),
    ('calculator.py', '.'),
    ('export_utils.py', '.'),
    ('gb_round.py', '.'),
    ('network_manager.py', '.'),
    ('seed_manager.py', '.'),
    ('logger_config.py', '.'),
    ('audit_logger.py', '.'),
]
binaries = []
hiddenimports = [
    'jinja2', 'jinja2.ext', 'sqlalchemy', 'flask_sqlalchemy', 'flask_cors',
    'werkzeug', 'qrcode', 'PIL', 'PIL.Image', 'PIL.ImageDraw',
    'reportlab', 'reportlab.graphics', 'reportlab.pdfgen', 'reportlab.lib',
    'reportlab.platypus', 'openpyxl', 'click', 'itsdangerous', 'markupsafe',
    'blinker', 'webview', 'webview.platforms', 'webview.platforms.edgechromium',
    'webview.platforms.winforms', 'webview.js', 'webview.util', 'clr',
    'pythonnet', 'pythonnet.runtime', 'System', 'System.Windows.Forms',
    'System.Threading', 'logger_config', 'hashlib', 'hmac', 'base64',
    'winreg', 'json', 'struct',
]
for pkg in ('jinja2', 'flask', 'werkzeug', 'webview', 'pythonnet'):
    _d, _b, _h = collect_all(pkg)
    datas += _d
    binaries += _b
    hiddenimports += _h

a = Analysis(
    ['entry.py'],
    pathex=[SPECPATH],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries + a.datas,
    exclude_binaries=False,
    name='三点比较式臭袋法臭气测定实验软件',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['factory_icon.ico'],
    manifest=os.path.join(SPECPATH, 'admin_manifest.xml'),
)
