# PyInstaller one-file build of the LITE GUI (no Docker):
#   pyinstaller --noconfirm --distpath dist-lite --workpath build-lite donghua-dl-lite.spec   ->  dist-lite/donghua-dl[.exe]
# The GUI starts its downloader by running the CLI binary next to it (donghua-dl-cli, see donghua-dl-lite-cli.spec).
# yt-dlp is NOT frozen: the app downloads the official zipapp at first run (lite/tools.py).
import sys

from PyInstaller.utils.hooks import collect_all

sys.path.insert(0, SPECPATH)
from lite.ytdlp_stdlib import MODULES as YTDLP_STDLIB  # noqa: E402

cffi_datas, cffi_binaries, cffi_hidden = collect_all("curl_cffi")
cert_datas, cert_binaries, cert_hidden = collect_all("certifi")

HIDDEN = ["worker", "gui.app", "gui.tree", "gui.settings_dialog", "gui.engine_core", "lite.engine", "lite.tools",
          "lite.worker_host", "donghua.importer", "donghua.envfile", "donghua.appsettings", "donghua.runcore",
          "donghua.netsettings", "donghua.sources.animexin", "donghua.sources.animekhor", "donghua.sources.lmanime",
          "donghua.sources.animekill", "donghua.sources.donghuastream", "donghua.sources.cffi_session",
          # stdlib that yt-dlp (imported from the downloaded zipapp) needs but nothing in this app imports
          "http.cookiejar", "http.cookies", "http.client", "html.parser", "xml.etree.ElementTree", "xml.dom.minidom",
          "sqlite3", "ctypes", "ctypes.util", "ssl", "secrets", "sched", "zipimport", "zipfile", "tarfile", "mimetypes",
          "email", "email.message", "email.utils", "email.header", "email.parser", "email.mime.text",
          "email.mime.multipart", "urllib.request", "urllib.parse", "urllib.error", "urllib.response", "hashlib", "hmac",
          "struct", "uuid", "base64", "binascii", "zlib", "bz2", "lzma", "gzip", "getpass", "netrc", "shlex", "optparse",
          "platform", "locale", "unicodedata", "ipaddress", "fractions", "decimal", "calendar", "importlib.metadata",
          "importlib.resources", "pkgutil", "queue", "socket", "select", "selectors", "threading", "concurrent.futures",
          "encodings.idna", "encodings.utf_8_sig", "json", "re", "random", "contextlib", "dataclasses", "typing",
          "textwrap", "traceback", "inspect", "ast", "tempfile", "shutil", "subprocess", "signal", "atexit", "xml.sax",
          "xml.parsers.expat", "http.server", "socketserver", "webbrowser", "copy"]
EXCLUDES = ["tkinter", "unittest", "pytest", "run", "gui.engine", "donghua.netmode", "yt_dlp"]

a = Analysis(["lite/gui_main.py"], pathex=[".", "container"], binaries=cffi_binaries + cert_binaries,
             datas=[("gui/assets", "gui/assets")] + cffi_datas + cert_datas,
             hiddenimports=HIDDEN + YTDLP_STDLIB + cffi_hidden + cert_hidden, excludes=EXCLUDES)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="donghua-dl", console=False, upx=False,
          icon="gui/assets/app_icon.ico" if sys.platform == "win32" else None)
