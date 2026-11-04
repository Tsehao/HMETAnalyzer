; Inno Setup script for HMET Analyzer (Windows)
; Build from software/:
;   ISCC.exe scripts\packaging\installer\hmet_analyzer.iss
; Requires the PyInstaller bundle at TMP\dev\software\dist\windows\HMETAnalyzer\ produced by
; scripts\packaging\build_windows_exe.py.

; Keep installer paths aligned with dev_env.py: repository checkouts use the
; repository TMP directory, while a standalone software copy uses software/TMP.
#if FileExists(AddBackslash(SourcePath) + "..\..\..\..\AGENTS.md") || FileExists(AddBackslash(SourcePath) + "..\..\..\..\docs\architecture\SOFTWARE_SCRIPTS_ORGANIZATION_PLAN.md")
  #define ManagedTmpRoot "..\..\..\..\TMP\dev\software"
#else
  #define ManagedTmpRoot "..\..\..\TMP\dev\software"
#endif

#define MyAppName "HMET Analyzer"
#define MyAppVersion "0.1.4"
#define MyAppLabel "alpha"
#define MyAppExeName "HMETAnalyzer.exe"

[Setup]
AppId={{7F6A2B10-93C4-4E28-8B1D-5A0C9E2F7A44}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion} {#MyAppLabel}
AppPublisher=HMET
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir={#ManagedTmpRoot}\dist\windows\installer
OutputBaseFilename=HMETAnalyzer-Setup-{#MyAppVersion}-{#MyAppLabel}
SetupIconFile={#ManagedTmpRoot}\build\windows\hmet.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
ChangesEnvironment=no
; The compressed payload exceeds the 4.2 GB single-Setup.exe limit; span it
; across setup.exe + setup-N.bin slices that must stay in the same folder.
DiskSpanning=yes
DiskSliceSize=2100000000

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#ManagedTmpRoot}\dist\windows\HMETAnalyzer\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent
