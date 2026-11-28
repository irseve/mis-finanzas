@echo off
REM Sonda WiFi para Windows. Edita estas dos líneas:
set VM_URL=http://IP_DEL_NAS:8428
set RUTAS=wifi24=Casa-2G,wifi5=Casa-5G

python "%~dp0probe.py" --role wifi --vm-url %VM_URL% --wifi-routes "%RUTAS%" --switch-minutes 5
pause
