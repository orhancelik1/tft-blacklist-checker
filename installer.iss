; Inno Setup 6 installer script for TFT Blacklist Checker
; Installs per-user under %LOCALAPPDATA%\Programs\TFT Blacklist Checker (no UAC needed)
; Supports silent auto-updates via /SILENT /CLOSEAPPLICATIONS /LAUNCHAPP=1

#ifndef MyAppVersion
  #define MyAppVersion "1.2.0"
#endif

#define MyAppName "TFT Blacklist Checker"
#define MyAppPublisher "TFT Blacklist Checker"
#define MyAppURL "https://github.com/orhancelik1/tft-blacklist-checker"
#define MyAppExeName "TFT-Blacklist-Checker.exe"

[Setup]
AppId={{8C9F6D2B-4E12-4F55-9A37-61C3E8B42D19}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} v{#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
LicenseFile=LICENSE
OutputDir=dist
OutputBaseFilename=TFT-Blacklist-Checker-Setup-v{#MyAppVersion}
SetupIconFile=assets\app_icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
CloseApplications=force
CloseApplicationsFilter=TFT-Blacklist-Checker.exe
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkablealone

[Files]
Source: "dist\TFT-Blacklist-Checker\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; Interactive install: offer "Launch TFT Blacklist Checker" checkbox on finish
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
; Silent auto-updater mode: relaunch automatically when /LAUNCHAPP=1 is passed
Filename: "{app}\{#MyAppExeName}"; Flags: nowait skipifnotsilent; Check: ShouldRelaunchAfterSilentUpdate

[Code]
function ShouldRelaunchAfterSilentUpdate: Boolean;
begin
  Result := ExpandConstant('{param:LAUNCHAPP|0}') = '1';
end;
