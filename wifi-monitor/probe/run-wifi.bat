@echo off
REM Sonda WiFi para Windows. Edita estas dos líneas:
set VM_URL=http://IP_DEL_NAS:8428
set RUTAS=wifi24=Totalplay-2.4G-3d18,wifi5=Totalplay-5G-3d18

python "%~dp0probe.py" --role wifi --vm-url %VM_URL% --wifi-routes "%RUTAS%" --switch-minutes 5 --speedtest-minutes 30
pause
