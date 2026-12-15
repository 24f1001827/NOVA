; Inno Setup Script for NOVA — Personal AI Computer Agent
; Compile with: iscc scripts\nova_installer.iss (after running scripts\build_exe.py)

#define MyAppName "NOVA"
#define MyAppVersion "0.1.1"
#define MyAppPublisher "Ashmit Ghose"
#define MyAppExeName "NOVA.exe"

[Setup]
AppId={{7A9B4C2D-4E5F-4A1B-9C8D-1E2F3A4B5C6D}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=NOVA-Setup-{#MyAppVersion}
SetupIconFile=..\assets\nova.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "Launch NOVA silently in the System Tray when Windows starts"; GroupDescription: "Startup"
Name: "installollama"; Description: "Install optional offline AI fallback (Ollama + qwen2.5:1.5b, ~1 GB)"; GroupDescription: "Offline Fallback"

[Files]
Source: "..\dist\NOVA\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\scripts\setup_ollama.ps1"; DestDir: "{app}\scripts"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\assets\nova.ico"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\assets\nova.ico"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--tray"; IconFilename: "{app}\assets\nova.ico"; Tasks: autostart

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\scripts\setup_ollama.ps1"""; Description: "Set up optional offline AI fallback (Ollama + qwen2.5:1.5b)"; Flags: waituntilterminated; Tasks: installollama
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
