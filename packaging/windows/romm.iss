; Inno Setup script for the RomM Windows installer (WSL2 based).
; Build: iscc /DAppVersion=5.5.2 romm.iss, with the dist\ files from `build-rootfs.sh <image> 5.5.2`.

#ifndef AppVersion
  #define AppVersion "0.0.0-dev"
#endif

[Setup]
AppId={{6C0E8B6E-2F4B-4E7A-9C1E-6F0D2B9A4D11}
AppName=RomM
AppVersion={#AppVersion}
AppPublisher=RomM
AppPublisherURL=https://romm.app
DefaultDirName={localappdata}\Programs\RomM
DefaultGroupName=RomM
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
OutputDir=dist
OutputBaseFilename=RomM-Setup-{#AppVersion}
Compression=lzma2/fast
SolidCompression=no
DisableProgramGroupPage=yes
UninstallDisplayName=RomM

[Files]
Source: "dist\RomM-{#AppVersion}.ps1"; DestDir: "{app}"; DestName: "RomM.ps1"; Flags: ignoreversion
Source: "dist\romm-wsl-{#AppVersion}.tar.gz"; DestDir: "{app}"; DestName: "romm-wsl.tar.gz"; Flags: ignoreversion nocompression

[Tasks]
Name: "autostart"; Description: "Start RomM when I sign in"
Name: "lan"; Description: "Let phones, handhelds and other computers on my network reach RomM (asks for admin rights, and switches all WSL distros to mirrored networking)"; Flags: unchecked; Check: SupportsMirroredNetworking

[Icons]
Name: "{group}\Open RomM"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\RomM.ps1"" open"
Name: "{group}\Stop RomM"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\RomM.ps1"" stop"
Name: "{group}\RomM logs"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\RomM.ps1"" logs"
Name: "{group}\RomM settings"; Filename: "notepad.exe"; Parameters: """{localappdata}\RomM\romm.env"""
Name: "{userstartup}\RomM"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\RomM.ps1"" start"; Tasks: autostart

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\RomM.ps1"" {code:InstallArgs}"; StatusMsg: "Setting up RomM in WSL..."; Flags: runhidden waituntilterminated
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\RomM.ps1"" enable-lan"; StatusMsg: "Opening RomM to your network..."; Flags: runhidden waituntilterminated; Tasks: lan
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\RomM.ps1"" open"; Description: "Open RomM"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\RomM.ps1"" uninstall {code:UninstallFlags}"; Flags: runhidden waituntilterminated; RunOnceId: "UnregisterRomM"

[Code]
var
  LibraryPage: TInputDirWizardPage;
  PortPage: TInputQueryWizardPage;
  KeepDataOnUninstall: Boolean;

function IsUpgrade(): Boolean;
begin
  Result := FileExists(ExpandConstant('{localappdata}\RomM\romm.env'));
end;

{ Windows PowerShell drops an empty quoted argument under -File, so upgrade passes no -Library or -Port. }
function InstallArgs(Param: String): String;
begin
  Result := '-Rootfs "' + ExpandConstant('{app}\romm-wsl.tar.gz') + '"';
  if IsUpgrade() then
    Result := 'upgrade ' + Result
  else
    Result := 'install ' + Result + ' -Library "' + LibraryPage.Values[0] + '" -Port ' + PortPage.Values[0];
end;

{ Mirrored networking needs Windows 11 22H2 (build 22621) or later. }
function SupportsMirroredNetworking(): Boolean;
var
  Version: TWindowsVersion;
begin
  GetWindowsVersionEx(Version);
  Result := Version.Build >= 22621;
end;

function WslReady(): Boolean;
var
  Code: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\wsl.exe'), '--status', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  if not WslReady() then
  begin
    MsgBox('RomM runs inside WSL2, which is not set up on this PC.' + #13#10#13#10 +
      'Open PowerShell as administrator, run:' + #13#10 +
      '    wsl --install --no-distribution' + #13#10 +
      'then restart Windows and run this installer again.', mbInformation, MB_OK);
    Result := False;
  end;
end;

procedure InitializeWizard();
begin
  LibraryPage := CreateInputDirPage(wpSelectDir, 'Game library',
    'Where are your ROMs?',
    'Pick the folder that holds your platform folders (for example D:\Games\ROMs\snes).',
    False, '');
  LibraryPage.Add('');
  PortPage := CreateInputQueryPage(LibraryPage.ID, 'Port',
    'Which port should RomM listen on?', 'RomM will be at http://localhost:<port>.');
  PortPage.Add('Port:', False);
  PortPage.Values[0] := '8080';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Port: Integer;
begin
  Result := True;
  if (CurPageID = LibraryPage.ID) and not DirExists(LibraryPage.Values[0]) then
  begin
    MsgBox('Pick the folder that holds your ROMs.', mbError, MB_OK);
    Result := False;
  end;
  if CurPageID = PortPage.ID then
  begin
    Port := StrToIntDef(Trim(PortPage.Values[0]), 0);
    if (Port < 1) or (Port > 65535) then
    begin
      MsgBox('Enter a port number between 1 and 65535.', mbError, MB_OK);
      Result := False;
    end
    else
      PortPage.Values[0] := IntToStr(Port);
  end;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := IsUpgrade() and ((PageID = LibraryPage.ID) or (PageID = PortPage.ID));
end;

function InitializeUninstall(): Boolean;
begin
  KeepDataOnUninstall := MsgBox('Keep your RomM data (database, saves, states, covers) so a later install picks it back up?' + #13#10#13#10 +
    'Choose No to delete it. Your ROM library folder is never touched.', mbConfirmation, MB_YESNO) = IDYES;
  Result := True;
end;

function UninstallFlags(Param: String): String;
begin
  if KeepDataOnUninstall then Result := '-KeepData' else Result := '';
end;
