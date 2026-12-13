; Inno Setup 6 script: makes dist\Orchestra Personnel Setup.exe from build\bundle (the version is inside,
; not in the file name, so the latest release's download link never changes).
; Build with packaging\build.bat (it makes the bundle first, then runs ISCC on this file).
;
; The program carries its own private Python (build\bundle\...\runtime), so the PC it's
; installed on needs no Python. Installs per user without admin rights. The user's data in
; %APPDATA%\Orchestra Personnel is never touched by installing, updating or uninstalling.

#define AppName "Orchestra Personnel"
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#define Bundle "..\build\bundle\Orchestra Personnel"
#define AppID "OrchestraPersonnel.Desktop"
#define AppGuid "6C1E7F4B-3B8A-4E7C-9F0D-0A9C2B6D5E31"

[Setup]
; Never change this: it's how a new installer finds the copy that's already there and replaces it.
AppId={{{#AppGuid}}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename={#AppName} Setup
SetupIconFile=app.ico
UninstallDisplayIcon={app}\app\app.ico
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
; Only one copy of Setup at a time (closing an older app can start its own downloaded update).
SetupMutex={#AppID}.Setup
; The app's single-instance mutex is checked in [Code] instead of AppMutex: an auto-update
; is started by the app itself and has to wait for it to close, and a hand-run Setup closes it.

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; An update replaces the program files completely (never the user's data, which lives elsewhere).
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\runtime"

[Files]
Source: "{#Bundle}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\app\desktop.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\app\app.ico"; AppUserModelID: "{#AppID}"; Comment: "Invite players and track who's playing"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\app\desktop.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\app\app.ico"; AppUserModelID: "{#AppID}"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\app\desktop.py"""; WorkingDir: "{app}\app"; Description: "Open {#AppName} now"; Flags: nowait postinstall skipifsilent
; After an auto-update the app asked to be reopened (/RELAUNCH=1).
Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\app\desktop.py"""; WorkingDir: "{app}\app"; Flags: nowait; Check: RelaunchAfterUpdate

[UninstallDelete]
; Python's cache files, made while the program runs.
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\runtime"

[Code]
const
  WebView2Key = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function HasWebView2: Boolean;
var
  V: String;
begin
  Result :=
    (RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\' + WebView2Key, 'pv', V) and (V <> '') and (V <> '0.0.0.0')) or
    (RegQueryStringValue(HKLM, 'SOFTWARE\' + WebView2Key, 'pv', V) and (V <> '') and (V <> '0.0.0.0')) or
    (RegQueryStringValue(HKCU, 'Software\' + WebView2Key, 'pv', V) and (V <> '') and (V <> '0.0.0.0'));
end;

const
  AppMutexName = 'Local\OrchestraPersonnel.SingleInstance';
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\' + '{' + '{#AppGuid}' + '}' + '_is1';
  WM_CLOSE = $0010;

var
  OldVersion: String;       { the version that's installed now; '' if none }

function FindWindowEx(Parent, After: HWND; ClassName: Longint; Title: String): HWND;
  external 'FindWindowExW@user32.dll stdcall';
function GetClassName(Wnd: HWND; Name: String; MaxCount: Integer): Integer;
  external 'GetClassNameW@user32.dll stdcall';

{ The installed version, '?' if the program is there without a record of it, '' if it isn't there. }
function FindOldVersion: String;
begin
  if RegQueryStringValue(HKCU, UninstallKey, 'DisplayVersion', Result) and (Result <> '') then Exit;
  if FileExists(ExpandConstant('{localappdata}\Programs\{#AppName}\app\desktop.py')) then
    Result := '?'
  else
    Result := '';
end;

function OldName: String;
begin
  if OldVersion = '?' then
    Result := 'An earlier version'
  else
    Result := 'Version ' + OldVersion;
end;

function AppIsOpen: Boolean;
begin
  Result := CheckForMutexes(AppMutexName);
end;

{ True as soon as the app is closed; False if it's still open after this long. }
function WaitForAppToClose(Seconds: Integer): Boolean;
var
  I: Integer;
begin
  for I := 1 to Seconds * 2 do
  begin
    if not AppIsOpen then Break;
    Sleep(500);
  end;
  Result := not AppIsOpen;
end;

{ Closes the app's window the way its X button does. The window class is checked because a
  folder window can have the same title. }
procedure CloseAppWindow;
var
  Wnd: HWND;
  Name: String;
  N: Integer;
begin
  Wnd := FindWindowEx(0, 0, 0, '{#AppName}');
  while Wnd <> 0 do
  begin
    SetLength(Name, 256);
    N := GetClassName(Wnd, Name, 256);
    if Pos('WindowsForms10.Window', Copy(Name, 1, N)) = 1 then
      PostMessage(Wnd, WM_CLOSE, 0, 0);
    Wnd := FindWindowEx(0, Wnd, 0, '{#AppName}');
  end;
end;

{ Runs after Install/Update is clicked, before any file is touched. Returning text stops Setup. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not AppIsOpen then Exit;
  if WizardSilent then
  begin
    { An auto-update: the app started us and is closing now. }
    if not WaitForAppToClose(120) then
      Result := '{#AppName} is still open.';
    Exit;
  end;
  if MsgBox('{#AppName} is open. Setup will close it now.' + #13#10#13#10 +
            'If you''re in the middle of typing something in it, save that first, then click OK.',
            mbInformation, MB_OKCANCEL) = IDOK then
  begin
    CloseAppWindow;
    if WaitForAppToClose(30) then Exit;
    while AppIsOpen do
      if MsgBox('{#AppName} didn''t close. Close it yourself, then click Retry.',
                mbError, MB_RETRYCANCEL) = IDCANCEL then Break;
  end;
  if AppIsOpen then
    Result := '{#AppName} is still open, so nothing was changed. Close it and run Setup again.';
end;

{ An update needs no choices: go straight to the page that says what will happen. }
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = wpSelectTasks) and (OldVersion <> '');
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpReady) and (OldVersion <> '') then
  begin
    WizardForm.PageNameLabel.Caption := 'Ready to update';
    WizardForm.PageDescriptionLabel.Caption := '{#AppName} is already on this PC.';
    WizardForm.ReadyLabel.Caption := 'Click Update to replace it with version {#AppVersion}.';
    WizardForm.NextButton.Caption := '&Update';
  end;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo,
  MemoGroupInfo, MemoTasksInfo: String): String;
begin
  if OldVersion = '' then
  begin
    Result := MemoDirInfo;
    if MemoTasksInfo <> '' then
      Result := Result + NewLine + NewLine + MemoTasksInfo;
  end
  else
    Result :=
      'Found:' + NewLine + Space + OldName + ', in ' + WizardDirValue + NewLine + NewLine +
      'Will be replaced with:' + NewLine + Space + 'Version {#AppVersion}' + NewLine + NewLine +
      'Kept as it is:' + NewLine + Space + 'Your players, concerts, invitations and settings';
end;
function RelaunchAfterUpdate: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

function InitializeUninstall: Boolean;
begin
  Result := True;
  while CheckForMutexes(AppMutexName) do
    if MsgBox('Orchestra Personnel is open. Close it, then click Retry.', mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
end;

function InitializeSetup: Boolean;
var
  Old, New: Int64;
begin
  Result := True;
  OldVersion := FindOldVersion;
  { Running an old Setup by mistake shouldn't quietly go backwards. }
  if StrToVersion(OldVersion, Old) and StrToVersion('{#AppVersion}', New) and (ComparePackedVersion(Old, New) > 0) then
    Result := SuppressibleMsgBox(
      'A newer version (' + OldVersion + ') is already installed. Replace it with the older version {#AppVersion}?',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
  if not Result then Exit;
  if not HasWebView2 then
    Result := SuppressibleMsgBox(
      'This PC seems to be missing Microsoft Edge WebView2, which Orchestra Personnel uses to show its window.' + #13#10#13#10 +
      'Windows 11 always has it. On Windows 10, get the free "Evergreen Bootstrapper" from' + #13#10 +
      'https://developer.microsoft.com/microsoft-edge/webview2/' + #13#10#13#10 +
      'Install anyway?', mbConfirmation, MB_YESNO, IDYES) = IDYES;
end;
