# -*- mode: python ; coding: utf-8 -*-

import certifi


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=[('app_icon.ico', '.'), ('static', 'static'), (certifi.where(), '.')],
    hiddenimports=['PyQt5.QtWebEngineWidgets', 'PyQt5.QtWebEngineCore', 'PyQt5.QtWidgets', 'PyQt5.QtCore', 'PyQt5.QtGui'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'matplotlib', 'scipy', 'torch', 'cv2',
        'PIL', 'pytest', 'unittest', 'IPython', 'pandas',
        'numpy.testing',
        'PyQt5.QtMultimedia', 'PyQt5.QtMultimediaWidgets',
        'PyQt5.QtSql', 'PyQt5.QtTest', 'PyQt5.QtXml', 'PyQt5.QtXmlPatterns',
        'PyQt5.QtBluetooth', 'PyQt5.QtSensors', 'PyQt5.QtLocation',
        'PyQt5.QtPositioning', 'PyQt5.QtNfc', 'PyQt5.QtRemoteObjects',
        'PyQt5.QtSerialPort', 'PyQt5.QtTextToSpeech', 'PyQt5.QtWebSockets',
        'PyQt5.QtDesigner', 'PyQt5.QtHelp', 'PyQt5.QtSvg',
        'PyQt5.QtOpenGL', 'PyQt5.QtDBus',
        'PyQt5.QtNetworkAuth', 'PyQt5.QtQuick3D',
    ],
    noarchive=False,
    optimize=1,
)

# Strip unused Qt QML assets, non-English WebEngine locales (52 langs, ~17 MB),
# and unused Qt translation packs while preserving QtWebEngine runtime DLLs/resources.
def _keep_qt_entry(entry):
    dest = str(entry[0]).replace('\\', '/').lower()
    if '/qtwebengine_locales/' in dest and not dest.endswith('/en-us.pak'):
        return False
    if '/qt5/translations/' in dest and '/qtwebengine_locales/' not in dest:
        if not (dest.endswith('_en.qm') or dest.endswith('en.qm')):
            return False
    if '/qt5/qml/' in dest:
        return False
    return True

a.datas = [d for d in a.datas if _keep_qt_entry(d)]
a.binaries = [b for b in a.binaries if _keep_qt_entry(b)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='AntigravityControlCenter',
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
    icon=['app_icon.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='AntigravityControlCenter',
)
