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

[Setup]
AppId={{6C1E7F4B-3B8A-4E7C-9F0D-0A9C2B6D5E31}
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
; The app's single-instance mutex is checked in [Code] instead of AppMutex: an auto-update
; is started by the app itself and has to wait for it to close.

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

function AppIsOpen: Boolean;
begin
  Result := CheckForMutexes(AppMutexName);
end;

{ False if the user gave up waiting for the app to be closed. }
function AppClosed: Boolean;
var
  I: Integer;
begin
  if WizardSilent then
    { An auto-update: the app started us and is closing now. Give it up to 2 minutes. }
    for I := 1 to 240 do
    begin
      if not AppIsOpen then Break;
      Sleep(500);
    end;
  while AppIsOpen do
    if SuppressibleMsgBox('Orchestra Personnel is open. Close it, then click Retry.',
                          mbError, MB_RETRYCANCEL, IDCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  Result := True;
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
begin
  Result := AppClosed;
  if not Result then Exit;
  if not HasWebView2 then
    Result := SuppressibleMsgBox(
      'This PC seems to be missing Microsoft Edge WebView2, which Orchestra Personnel uses to show its window.' + #13#10#13#10 +
      'Windows 11 always has it. On Windows 10, get the free "Evergreen Bootstrapper" from' + #13#10 +
      'https://developer.microsoft.com/microsoft-edge/webview2/' + #13#10#13#10 +
      'Install anyway?', mbConfirmation, MB_YESNO, IDYES) = IDYES;
end;
