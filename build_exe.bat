@echo off
rem Build a single-file exe. Run from the project root.
py -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "歌词投影" ^
  --icon "assets\icon.ico" ^
  --collect-submodules winrt ^
  --hidden-import winrt.windows.media.ocr ^
  --hidden-import winrt.windows.media.control ^
  --hidden-import winrt.windows.graphics.imaging ^
  --hidden-import winrt.windows.storage.streams ^
  --hidden-import winrt.windows.globalization ^
  --hidden-import winrt.windows.foundation ^
  --hidden-import winrt.windows.foundation.collections ^
  run.py
echo.
echo Done. See dist\歌词投影.exe
pause