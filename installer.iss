; Inno Setup script (optional). Build PCRemote.exe first with build.bat, then compile this in Inno Setup.
[Setup]
AppName=PC Remote
AppVersion=4.8
DefaultDirName={autopf}\PCRemote
DefaultGroupName=PC Remote
OutputBaseFilename=PCRemote-Setup
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible

[Files]
Source: "dist\PCRemote.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\PC Remote"; Filename: "{app}\PCRemote.exe"
Name: "{autostartup}\PC Remote"; Filename: "{app}\PCRemote.exe"; Parameters: "--hidden"; Tasks: autostart

[Tasks]
Name: "autostart"; Description: "تشغيل PC Remote مع ويندوز"; Flags: unchecked
Name: "firewall"; Description: "حصر المنفذ 8765 على شبكة Tailscale في جدار الحماية (موصى به)"; Flags: checkedonce

[Run]
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""PCRemote (Tailscale only)"" dir=in action=allow protocol=TCP localport=8765 remoteip=100.64.0.0/10,fd7a:115c:a1e0::/48 profile=any"; Flags: runhidden; Tasks: firewall
Filename: "{app}\PCRemote.exe"; Description: "تشغيل البرنامج الآن"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""PCRemote (Tailscale only)"""; Flags: runhidden
