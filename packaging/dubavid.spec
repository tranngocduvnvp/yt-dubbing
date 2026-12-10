# PyInstaller — đóng gói ứng dụng desktop dubAvid (chạy: python packaging/build.py)
# Ra dist/dubavid/ (một thư mục: khởi động nhanh hơn bản một-file, Qt WebEngine cần nhiều file kèm).
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
WIN = sys.platform == "win32"

datas = [
    (str(ROOT / "ytdub/desktop/ui"), "ytdub/desktop/ui"),
    (str(ROOT / "ytdub/fonts"), "ytdub/fonts"),
    (str(ROOT / "extension"), "extension"),
    (str(ROOT / "colab"), "colab"),
    (str(ROOT / "asr"), "asr"),
    (str(ROOT / "packaging/icon.png"), "packaging"),
]
datas += collect_data_files("imageio_ffmpeg")  # ffmpeg tĩnh — máy người dùng không cần cài ffmpeg
datas += collect_data_files("edge_tts")
datas += collect_data_files("webview")
datas += collect_data_files("curl_cffi")

hidden = collect_submodules("yt_dlp") + collect_submodules("edge_tts") + collect_submodules("curl_cffi") + ["webview", "zstandard"]
hidden += ["webview.platforms.edgechromium", "webview.platforms.winforms"] if WIN else ["webview.platforms.qt"]

excludes = ["tkinter", "pytest", "matplotlib", "IPython", "PIL"]
if WIN:
    excludes += ["PyQt6", "PyQt5", "qtpy"]  # Windows dùng WebView2, không cần Qt
else:
    excludes += ["PyQt5", "clr", "pythonnet"]

a = Analysis(
    [str(ROOT / "packaging/launcher.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hidden,
    excludes=excludes,
    noarchive=False,
)

# Qt đi kèm cả bộ (~470 MB) — cửa sổ chỉ cần Widgets + WebEngine. Bỏ phần không dùng cho gói nhỏ lại.
DROP = ("Quick3D", "QuickControls2", "QuickDialogs2", "QuickTemplates2", "QuickParticles", "QuickShapes",
        "QuickTimeline", "QuickVectorImage", "QuickEffects", "Multimedia", "SpatialAudio", "RemoteObjects", "Sensors",
        "TextToSpeech", "Qt6Test", "QtTest", "Qt6Pdf", "ShaderTools", "VirtualKeyboard", "Charts", "DataVisualization",
        "Graphs", "Location", "Qt63D", "Scxml", "StateMachine", "Bluetooth", "Nfc", "SerialPort", "WebSockets",
        "Designer", "Help", "Lottie", "Labs")


def keep(entry) -> bool:
    dest = entry[0].replace("\\", "/")
    if "PyQt6/Qt6/qml/" in dest:
        return False
    if "PyQt6/Qt6/translations/" in dest:
        name = dest.rsplit("/", 1)[-1]
        return "qtwebengine_locales" in dest and name in ("en-US.pak", "vi.pak")
    return not ("PyQt6" in dest and any(k in dest for k in DROP))


a.binaries = [b for b in a.binaries if keep(b)]
a.datas = [d for d in a.datas if keep(d)]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="dubavid",
    console=False,  # không bật cửa sổ đen trên Windows; log xem trong tab Nhật ký
    icon=str(ROOT / ("packaging/icon.ico" if WIN else "packaging/icon.png")),
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="dubavid", upx=False)
