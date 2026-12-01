# PyInstaller one-file build:  pyinstaller --noconfirm donghua-dl-gui.spec   ->  dist/donghua-dl-gui.exe
# The exe finds the project (settings.ini, .env, docker-compose.yml, cache/) one folder above dist/.
a = Analysis(["run_gui.py"], pathex=["."], hiddenimports=["run", "gui.tree", "gui.settings_dialog", "donghua.importer", "donghua.envfile", "donghua.appsettings", "donghua.sources.lmanime", "donghua.sources.animekill", "donghua.sources.donghuastream"], excludes=["tkinter", "unittest", "pytest"], datas=[("gui/assets", "gui/assets")])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="donghua-dl-gui", console=False, upx=False, icon="gui/assets/app_icon.ico")
