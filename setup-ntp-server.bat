@echo off
rem Makes this PC the time server (NTP, UDP 123) for the cameras on 192.168.50.x.
rem Set every camera to: Date and time - Automatically - server 192.168.50.100
rem Needs administrator rights: it asks for them itself.

net session >nul 2>&1
if errorlevel 1 (
  echo Asking for administrator rights...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

echo.
echo == Turning on the Windows NTP server ==
reg add "HKLM\SYSTEM\CurrentControlSet\Services\W32Time\TimeProviders\NtpServer" /v Enabled /t REG_DWORD /d 1 /f
rem 5 = always a time server, and a reliable source even with no internet upstream
reg add "HKLM\SYSTEM\CurrentControlSet\Services\W32Time\Config" /v AnnounceFlags /t REG_DWORD /d 5 /f
sc config w32time start= auto
net stop w32time >nul 2>&1
net start w32time
w32tm /config /update

echo.
echo == Allowing NTP (UDP 123) in through the firewall ==
netsh advfirewall firewall delete rule name="VRCS NTP server" >nul 2>&1
netsh advfirewall firewall add rule name="VRCS NTP server" dir=in action=allow protocol=UDP localport=123 profile=any

echo.
echo == Check ==
w32tm /query /configuration | findstr /i "NtpServer Enabled AnnounceFlags"
w32tm /stripchart /computer:127.0.0.1 /samples:2 /dataonly

echo.
echo Done. On every camera: Setup - Date and time - Automatically - NTP server 192.168.50.100 - Update.
pause
