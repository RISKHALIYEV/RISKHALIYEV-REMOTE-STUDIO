@echo off
setlocal EnableExtensions
color 0E
rem ===========================================================================
rem  RISKHALIYEV REMOTE STUDIO - one-file installer (double-click this file)
rem    install.bat            install or update everything
rem    install.bat start      start the bridge (the desktop shortcut uses this)
rem    install.bat uninstall  remove everything
rem  If bridge.py / index.html / riskhaliyev_remote_studio.py are NOT next to this file,
rem  they are downloaded automatically from your GitHub repository.
rem ===========================================================================
set "REPO=riskhaliyev/RISKHALIYEV-REMOTE-STUDIO"
set "APP=%LOCALAPPDATA%\RiskhaliyevRemoteStudio"
set "DATA=%APPDATA%\RiskhaliyevRemoteStudio"
set "VENV=%APP%\venv"
set "LOG=%TEMP%\rrs_install.log"
if /I "%~1"=="start" goto :start
if /I "%~1"=="uninstall" goto :uninstall
if not "%OS%"=="Windows_NT" ( echo This installer is for Windows only. & pause & exit /b 1 )
title RISKHALIYEV REMOTE STUDIO - Installer
echo RISKHALIYEV REMOTE STUDIO installer %DATE% %TIME% > "%LOG%"
echo.
echo   ======================================================
echo     RISKHALIYEV REMOTE STUDIO  -  automatic installation
echo   ======================================================
echo     Nothing to type. It takes about 2-5 minutes.
echo.
if not exist "%APP%" mkdir "%APP%"
if not exist "%DATA%" mkdir "%DATA%"
if exist "%DATA%\repo.txt" set /p REPO=<"%DATA%\repo.txt"

set "SRC=%~dp0"
if "%SRC:~-1%"=="\" set "SRC=%SRC:~0,-1%"

echo [1/7] Getting program files...
set "NEED=0"
if /I "%~1"=="update" set "NEED=1"
for %%F in (bridge.py index.html riskhaliyev_remote_studio.py) do if not exist "%SRC%\%%F" set "NEED=1"
if "%NEED%"=="1" goto :download
for %%F in (bridge.py index.html riskhaliyev_remote_studio.py) do copy /Y "%SRC%\%%F" "%APP%\%%F" >> "%LOG%" 2>&1
if /I not "%SRC%"=="%APP%" copy /Y "%~f0" "%APP%\install.bat" >> "%LOG%" 2>&1
echo       Using the files next to install.bat
goto :files_ok

:download
set "TRIES=0"
:dl_again
set "DLFAIL=0"
echo       Downloading from github.com/%REPO% ...
for %%F in (bridge.py index.html riskhaliyev_remote_studio.py) do (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "try{[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/%REPO%/main/%%F' -OutFile '%APP%\%%F.part';Move-Item -Force '%APP%\%%F.part' '%APP%\%%F';exit 0}catch{exit 1}" >> "%LOG%" 2>&1
  if errorlevel 1 set "DLFAIL=1"
)
if "%DLFAIL%"=="0" goto :dl_ok
set /a TRIES+=1
if %TRIES% GEQ 3 ( echo [X] Could not download the files. Check the internet and that the repository is Public. & goto :fail )
echo       Download failed. Type your GitHub address as  username/repository  and press Enter.
set /p REPO=      Repository [%REPO%]: 
goto :dl_again
:dl_ok
> "%DATA%\repo.txt" echo %REPO%
if /I not "%SRC%"=="%APP%" copy /Y "%~f0" "%APP%\install.bat" >> "%LOG%" 2>&1
:files_ok

echo [2/7] Looking for Python...
call :findpy
if not defined PY (
  echo       Not found - installing Python 3.12 for this user only...
  where winget >nul 2>&1 && winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements >> "%LOG%" 2>&1
  call :findpy
)
if not defined PY (
  echo       Downloading Python from python.org...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' -OutFile '%TEMP%\rrs_python.exe'" >> "%LOG%" 2>&1
  if exist "%TEMP%\rrs_python.exe" "%TEMP%\rrs_python.exe" /quiet InstallAllUsers=0 PrependPath=0 Include_test=0 Include_launcher=0 >> "%LOG%" 2>&1
  call :findpy
)
if not defined PY ( echo [X] Could not install Python automatically. & goto :fail )
echo       OK: %PY%

echo [3/7] Installing the companion app (the slowest step)...
if not exist "%VENV%\Scripts\python.exe" "%PY%" -m venv "%VENV%" >> "%LOG%" 2>&1
if not exist "%VENV%\Scripts\python.exe" ( echo [X] Could not create the Python environment. & goto :fail )
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade aiohttp segno mss Pillow >> "%LOG%" 2>&1
if errorlevel 1 ( echo [X] Python packages failed to install - check your internet. & goto :fail )
"%VENV%\Scripts\python.exe" -c "import sys;sys.path.insert(0,r'%APP%');import bridge;bridge.load_config();print('RRS_KEY_OK')" >> "%LOG%" 2>&1
if errorlevel 1 ( echo [X] Could not create your private key. & goto :fail )
echo       OK - private pairing key created

echo [4/7] Installing the remote-access helper (Cloudflare Tunnel, free)...
if not exist "%DATA%\cloudflared.exe" powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe' -OutFile '%DATA%\cloudflared.exe'" >> "%LOG%" 2>&1
if exist "%DATA%\cloudflared.exe" ( echo       OK ) else ( echo       [!] Download failed - Wi-Fi mode works; run install.bat again later for Internet mode. )

echo [5/7] Installing the Blender add-on...
set "BCOUNT=0"
set "BOK=0"
set "RRS_ADDON_SRC=%APP%\riskhaliyev_remote_studio.py"
if defined RRS_BLENDER if exist "%RRS_BLENDER%" call :addon "%RRS_BLENDER%"
for /d %%D in ("%ProgramFiles%\Blender Foundation\Blender*") do if exist "%%D\blender.exe" call :addon "%%D\blender.exe"
for /d %%D in ("%ProgramFiles(x86)%\Blender Foundation\Blender*") do if exist "%%D\blender.exe" call :addon "%%D\blender.exe"
if exist "%ProgramFiles(x86)%\Steam\steamapps\common\Blender\blender.exe" call :addon "%ProgramFiles(x86)%\Steam\steamapps\common\Blender\blender.exe"
if exist "%ProgramFiles%\Steam\steamapps\common\Blender\blender.exe" call :addon "%ProgramFiles%\Steam\steamapps\common\Blender\blender.exe"
if "%BOK%"=="0" (
  echo       [!] The add-on could not be installed automatically.
  powershell -NoProfile -Command "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.MessageBox]::Show('One manual step (only once): open Blender > Edit > Preferences > Add-ons > Install from Disk (or Install...), choose this file:`n`n%APP%\riskhaliyev_remote_studio.py`n`nthen tick RISKHALIYEV Remote Studio.','RISKHALIYEV REMOTE STUDIO') | Out-Null"
)

echo [6/7] Allowing phone access on your Wi-Fi (Windows will ask once - press Yes)...
> "%TEMP%\rrs_fw.cmd" echo @echo off
>> "%TEMP%\rrs_fw.cmd" echo netsh advfirewall firewall delete rule name="RISKHALIYEV Remote Studio" ^>nul 2^>^&1
>> "%TEMP%\rrs_fw.cmd" echo netsh advfirewall firewall add rule name="RISKHALIYEV Remote Studio" dir=in action=allow protocol=TCP localport=8765 remoteip=localsubnet profile=any
powershell -NoProfile -Command "try{Start-Process -FilePath '%TEMP%\rrs_fw.cmd' -Verb RunAs -Wait -WindowStyle Hidden}catch{exit 1}" >> "%LOG%" 2>&1
if errorlevel 1 ( echo       Skipped - Internet mode still works; for Wi-Fi mode allow it when Windows asks. ) else ( echo       OK )

echo [7/7] Creating shortcuts...
set "SU=0"
choice /C YN /N /T 12 /D N /M "      Start the bridge automatically when Windows starts? [Y/N] (N in 12 s) "
if not errorlevel 2 set "SU=1"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws=New-Object -ComObject WScript.Shell; $dirs=@([Environment]::GetFolderPath('Desktop'),[Environment]::GetFolderPath('Programs')); if (%SU% -eq 1) {$dirs+=[Environment]::GetFolderPath('Startup')}; foreach($d in $dirs){$l=$ws.CreateShortcut((Join-Path $d 'RISKHALIYEV Remote Studio.lnk'));$l.TargetPath='%APP%\install.bat';$l.Arguments='start';$l.WorkingDirectory='%APP%';$l.Save()}" >> "%LOG%" 2>&1
echo.
color 0A
echo   ======================  DONE!  ======================
echo    Starting now. On your phone: open the camera app and
echo    scan the QR code that appears on this PC's screen.
echo    Open Blender too (the add-on starts by itself).
echo   =====================================================
timeout /t 6 >nul
start "" "%APP%\install.bat" start
exit /b 0

:addon
echo       Blender found: %~1
"%~1" -b --python-expr "import bpy,shutil,os,addon_utils;d=bpy.utils.user_resource('SCRIPTS',path='addons',create=True);shutil.copy(os.environ['RRS_ADDON_SRC'],d);addon_utils.modules_refresh();bpy.ops.preferences.addon_enable(module='riskhaliyev_remote_studio');bpy.ops.wm.save_userpref();print('RRS_ADDON_OK')" > "%TEMP%\rrs_blender.log" 2>&1
type "%TEMP%\rrs_blender.log" >> "%LOG%"
findstr /C:"RRS_ADDON_OK" "%TEMP%\rrs_blender.log" >nul && ( set /a BOK+=1 & echo         add-on installed ) || echo         [!] failed for this Blender - see %LOG%
set /a BCOUNT+=1
exit /b 0

:findpy
set "PY="
for %%P in ("%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" "%ProgramFiles%\Python312\python.exe" "%ProgramFiles%\Python311\python.exe") do (
  if not defined PY if exist %%P set "PY=%%~P"
)
if not defined PY (
  for /f "usebackq delims=" %%A in (`py -3 -c "import sys;print(sys.executable)" 2^>nul`) do if not defined PY set "PY=%%A"
)
exit /b 0

:start
title RISKHALIYEV REMOTE STUDIO - bridge (keep this window open)
if not exist "%VENV%\Scripts\python.exe" ( echo Not installed yet - double-click install.bat first. & pause & exit /b 1 )
cd /d "%APP%"
"%VENV%\Scripts\python.exe" bridge.py %2 %3
echo.
echo The bridge stopped. See README.md - Troubleshooting.
pause
exit /b 0

:uninstall
echo This removes RISKHALIYEV REMOTE STUDIO, its shortcuts and the Blender add-on.
choice /C YN /N /M "Continue? [Y/N] "
if errorlevel 2 exit /b 0
taskkill /F /IM cloudflared.exe >nul 2>&1
del /Q "%USERPROFILE%\Desktop\RISKHALIYEV Remote Studio.lnk" "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\RISKHALIYEV Remote Studio.lnk" "%APPDATA%\Microsoft\Windows\Start Menu\Programs\RISKHALIYEV Remote Studio.lnk" >nul 2>&1
for /d %%V in ("%APPDATA%\Blender Foundation\Blender\*") do del /Q "%%V\scripts\addons\riskhaliyev_remote_studio.py" >nul 2>&1
> "%TEMP%\rrs_fw.cmd" echo netsh advfirewall firewall delete rule name="RISKHALIYEV Remote Studio"
powershell -NoProfile -Command "try{Start-Process -FilePath '%TEMP%\rrs_fw.cmd' -Verb RunAs -Wait -WindowStyle Hidden}catch{}" >nul 2>&1
choice /C YN /N /M "Also delete your pairing key and settings? [Y/N] "
if not errorlevel 2 rmdir /S /Q "%DATA%"
start "" /min cmd /c "timeout /t 6 >nul & rmdir /S /Q ""%APP%"""
echo Uninstalled. Restart Blender to finish removing the add-on.
timeout /t 3 >nul
exit /b 0

:fail
color 0C
echo.
echo   Installation stopped. Last lines of the log (%LOG%):
powershell -NoProfile -Command "Get-Content -Tail 12 '%LOG%'"
echo.
echo   Fix the problem (usually internet) and double-click install.bat again - it continues safely.
pause
exit /b 1
