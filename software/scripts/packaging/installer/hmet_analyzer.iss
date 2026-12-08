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
#define MyAppVersion "0.2.1"
#define MyAppLabel "beta"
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
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
ChangesEnvironment=no
; The public slim bundle (--without-third-party-assets, no PyTorch) fits in a
; single Setup.exe. A full internal bundle exceeds the 4.2 GB single-file
; limit: compile it with `ISCC /DFullBundle ...` to span setup.exe + .bin slices.
#ifdef FullBundle
DiskSpanning=yes
DiskSliceSize=2100000000
#endif

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; 0.2.0 shipped the assistant knowledge as loose Markdown folders. Loose files win
; over knowledge.hmetkb, so remove them when installing over an older version.
Type: filesandordirs; Name: "{app}\assets\knowledge\software"
Type: filesandordirs; Name: "{app}\assets\knowledge\faq"
Type: filesandordirs; Name: "{app}\assets\knowledge\eye_tracking"
Type: filesandordirs; Name: "{app}\assets\knowledge\device_notes"

[Files]
Source: "{#ManagedTmpRoot}\dist\windows\HMETAnalyzer\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; The exe asks for administrator rights (uac_admin in the PyInstaller spec), so
; start it through the shell; a plain CreateProcess from setup fails with error 740.
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent shellexec

; Clean uninstall. The app downloads FFmpeg, PyTorch, models and source trees
; beside the executable after installation, so the uninstaller does not know
; these files. Remove only the folders the app itself creates there; never the
; whole {app}: a frozen build uses the start folder (usually {app}) as its
; workspace, so user projects can live in it.
[UninstallDelete]
Type: filesandordirs; Name: "{app}\tools"
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\assets"
Type: filesandordirs; Name: "{app}\materials"
Type: filesandordirs; Name: "{app}\_internal"
Type: dirifempty; Name: "{app}"

[Code]
const
  UserDataDir = '{localappdata}\HMET Analyzer';
  SettingsKey = 'Software\HMET\HMET Analyzer';
  ManifestName = 'external_components.txt';

function ReadExternalComponents(): String;
var
  Lines: TArrayOfString;
  I: Integer;
begin
  Result := '';
  if LoadStringsFromFile(ExpandConstant(UserDataDir) + '\' + ManifestName, Lines) then
    for I := 0 to GetArrayLength(Lines) - 1 do
      if Trim(Lines[I]) <> '' then
        Result := Result + #13#10 + '  ' + Trim(Lines[I]);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ExternalList: String;
  RemoveData: Boolean;
begin
  if CurUninstallStep <> usPostUninstall then
    exit;
  { Silent uninstalls keep user data; the user can delete it later. }
  if UninstallSilent then
    exit;
  RemoveData := MsgBox(
    'Also remove HMET Analyzer data on this computer?' + #13#10 + #13#10 +
    'This deletes settings, logs, imported GPS basemaps and components downloaded to ' +
    ExpandConstant(UserDataDir) + ', so a new installation starts clean.' + #13#10 +
    'Projects and recordings are not deleted.' + #13#10 + #13#10 +
    '同时删除本机上的 HMET Analyzer 数据？' + #13#10 +
    '将删除设置、日志、导入的 GPS 底图，以及下载到上述用户目录的组件，重新安装时从头开始。项目和录制数据不会被删除。',
    mbConfirmation, MB_YESNO) = IDYES;
  if not RemoveData then
    exit;
  { Read the list before its folder is deleted. }
  ExternalList := ReadExternalComponents();
  DelTree(ExpandConstant(UserDataDir), True, True, True);
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, SettingsKey);
  RegDeleteKeyIfEmpty(HKEY_CURRENT_USER, 'Software\HMET');
  if ExternalList <> '' then
    MsgBox(
      'These components were downloaded to folders you chose and were not deleted. ' +
      'Remove them yourself if you no longer need them:' + #13#10 +
      '以下组件下载到了您自选的文件夹，未被删除。如不再需要，请手动删除：' + ExternalList,
      mbInformation, MB_OK);
end;
