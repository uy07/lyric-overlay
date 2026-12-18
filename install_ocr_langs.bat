@echo off
rem ============================================================
rem  安装日语 / 英语 OCR 语言包（Windows 可选功能）
rem  请右键本文件 -> 以管理员身份运行。安装完成后重启「歌词投影」。
rem  中文 OCR 系统自带；英语可被中文引擎识别，日语必须装 ja-JP 包。
rem ============================================================
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo 请右键本脚本，选择“以管理员身份运行”。
    pause
    exit /b 1
)
DISM /Online /Add-Capability /CapabilityName:Language.OCR~~~ja-JP~0.0.1.0
DISM /Online /Add-Capability /CapabilityName:Language.OCR~~~en-US~0.0.1.0
echo.
echo 安装完成。请重启「歌词投影」。
pause