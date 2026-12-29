; Inno Setup script for the Androidbox installer. build.ps1 compiles it and passes the version.
; The wizard artwork in installer\ comes from installer\make_art.py.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{A34B18DE-2373-4C2B-8241-2922464CCACB}
AppName=Androidbox
AppVersion={#AppVersion}
AppPublisher=Wolklaw
AppPublisherURL=https://github.com/eddielee214/AndroidBox-zh
AppSupportURL=https://github.com/eddielee214/AndroidBox-zh/issues
AppUpdatesURL=https://github.com/eddielee214/AndroidBox-zh/releases
VersionInfoVersion={#AppVersion}
VersionInfoCompany=Wolklaw
VersionInfoDescription=Androidbox 安装程序
; Program Files for everyone by default. The first page offers "just for me" to people without admin rights
DefaultDirName={code:DefaultDir}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=LICENSE
SetupIconFile=assets\androidbox.ico
UninstallDisplayIcon={app}\Androidbox.exe
UninstallDisplayName=Androidbox
WizardStyle=modern dark
DisableWelcomePage=no
WizardSizePercent=110
WizardImageFile=installer\welcome-202.png,installer\welcome-336.png,installer\welcome-534.png
WizardImageBackColor=#17191c
WizardSmallImageFile=installer\badge-58.png,installer\badge-77.png,installer\badge-97.png,installer\badge-124.png,installer\badge-159.png
Compression=lzma2/max
SolidCompression=yes
OutputDir=dist
OutputBaseFilename=Androidbox-Setup-{#AppVersion}
AppMutex=Local\Androidbox,Local\DroidCore
; AppMutex already stops Setup while Androidbox runs. Restart Manager's "close these applications" check also
; listed unrelated programs such as Chrome and blocked updates, so it is off
CloseApplications=no
; Setup puts the `androidbox` command on PATH
ChangesEnvironment=yes

[Languages]
; 汉化版 安装向导的简体中文语言文件取自 Inno Setup 官方仓库 is-6_7_1 标签的
; Files/Languages/Unofficial/ChineseSimplified.isl(CI 用的 6.7.1 还没把它列为自带语言)
Name: "chinesesimp"; MessagesFile: "installer\ChineseSimplified.isl"

[Messages]
WelcomeLabel1=在电脑上运行 Android %n没有广告
WelcomeLabel2=Androidbox 用你的显卡运行 Google 官方的 Android 模拟器 带 Google Play 游戏键位 还能同时运行多个 Android %n%n即将安装 Androidbox {#AppVersion}(汉化版) Android 本身会在第一次打开时从 Google 下载
LicenseLabel=Androidbox 是免费的开源软件 以下是它的许可协议
SelectTasksLabel2=除了安装 Androidbox 还要让安装程序做些什么
FinishedHeadingLabel=Androidbox 已就绪
FinishedLabelNoIcons=Androidbox 已安装 打开它并选择 下载并安装 来获取 Android
FinishedLabel=Androidbox 已安装 从开始菜单打开它 并选择 下载并安装 来获取 Android
FinishedRestartLabel=Windows 需要重启才能完成开启 Windows 虚拟机监控程序平台 Android 运行需要它 现在重启吗

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "hypervisor"; Description: "开启 Windows 虚拟机监控程序平台(没有它 Android 无法启动 需要重启)"; GroupDescription: "Windows"; Check: HypervisorOff

[Files]
Source: "dist\Androidbox\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; The `androidbox` command. Only this small folder goes on PATH, so the app's own DLLs never shadow another
; program's
Source: "packaging\windows\androidbox.cmd"; DestDir: "{app}\bin"; Flags: ignoreversion

[InstallDelete]
; Left over from the two releases that were called DroidCore
Type: files; Name: "{app}\DroidCore.exe"
Type: files; Name: "{autoprograms}\DroidCore.lnk"
Type: files; Name: "{autodesktop}\DroidCore.lnk"

[Icons]
Name: "{autoprograms}\Androidbox"; Filename: "{app}\Androidbox.exe"
Name: "{autodesktop}\Androidbox"; Filename: "{app}\Androidbox.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Androidbox.exe"; Description: "{cm:LaunchProgram,Androidbox}"; Flags: nowait postinstall skipifsilent runasoriginaluser; Check: not RestartNeeded

[Code]
const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{A34B18DE-2373-4C2B-8241-2922464CCACB}_is1';

var
  Restart: Boolean;

// {autopf} gave "Program Files (x86)" to people who picked "just for me", which they can't write to
function DefaultDir(Param: String): String;
begin
  if IsAdminInstallMode then
    Result := ExpandConstant('{commonpf64}\Androidbox')
  else
    Result := ExpandConstant('{userpf}\Androidbox');
end;

function RestartNeeded: Boolean;
begin
  Result := Restart;
end;

function NeedRestart: Boolean;
begin
  Result := Restart;
end;

// Android's emulator runs on Windows Hypervisor Platform, whose library only exists while the feature is on
function HypervisorOff: Boolean;
begin
  Result := IsAdminInstallMode and not FileExists(ExpandConstant('{sys}\WinHvPlatform.dll'));
end;

procedure TurnOnHypervisor;
var
  Code: Integer;
begin
  WizardForm.StatusLabel.Caption := '正在开启 Windows 虚拟机监控程序平台...';
  WizardForm.FilenameLabel.Caption := '';
  if Exec(ExpandConstant('{sys}\dism.exe'), '/online /enable-feature /featurename:HypervisorPlatform /all /norestart',
          '', SW_HIDE, ewWaitUntilTerminated, Code) and ((Code = 0) or (Code = 3010)) then
    Restart := True
  else
    SuppressibleMsgBox('Windows 没能开启 Windows 虚拟机监控程序平台 第一次打开 Androidbox 时 ' +
                       '它会告诉你如何手动开启', mbInformation, MB_OK, IDOK);
end;

// Earlier versions installed for the current user only. Remove that copy when installing for everyone, so there
// aren't two Androidboxes and two Start menu entries. Its instances and profiles are not touched.
procedure RemoveUserInstall;
var
  Uninstaller: String;
  Code: Integer;
begin
  if IsAdminInstallMode and RegQueryStringValue(HKCU, UninstallKey, 'UninstallString', Uninstaller) then
  begin
    Uninstaller := RemoveQuotes(Uninstaller);
    if FileExists(Uninstaller) then
      Exec(Uninstaller, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, Code);
  end;
end;

// PATH for everyone in an install for everyone, the user's own PATH in a "just for me" install
function EnvironmentKey: String;
begin
  if IsAdminInstallMode then
    Result := 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
  else
    Result := 'Environment';
end;

function CommandFolder: String;
begin
  Result := ExpandConstant('{app}\bin');
end;

function OnPath(Paths, Folder: String): Boolean;
begin
  Result := Pos(';' + Uppercase(Folder) + ';', ';' + Uppercase(Paths) + ';') > 0;
end;

procedure AddCommandToPath;
var
  Paths: String;
begin
  if not RegQueryStringValue(HKA, EnvironmentKey, 'Path', Paths) then
    Paths := '';
  if OnPath(Paths, CommandFolder) then
    Exit;
  if (Paths <> '') and (Copy(Paths, Length(Paths), 1) <> ';') then
    Paths := Paths + ';';
  RegWriteExpandStringValue(HKA, EnvironmentKey, 'Path', Paths + CommandFolder);
end;

procedure RemoveCommandFromPath;
var
  Paths: String;
  Position: Integer;
begin
  if not RegQueryStringValue(HKA, EnvironmentKey, 'Path', Paths) or not OnPath(Paths, CommandFolder) then
    Exit;
  Paths := ';' + Paths + ';';
  Position := Pos(';' + Uppercase(CommandFolder) + ';', Uppercase(Paths));
  Delete(Paths, Position, Length(CommandFolder) + 1);
  RegWriteExpandStringValue(HKA, EnvironmentKey, 'Path', Copy(Paths, 2, Length(Paths) - 2));
end;

// The process that carries a camera to a running Android is Androidbox.exe too, and can outlive the window, which
// is all AppMutex sees. While it runs the file can't be replaced or removed, so it is ended; its Android carries on
procedure EndCameraHelpers;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
       '-NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name=''Androidbox.exe''\" | ' +
       'Where-Object CommandLine -like ''* camera-feed *'' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; ' +
       'Wait-Process -Id $_.ProcessId -Timeout 10 -ErrorAction SilentlyContinue }"',
       '', SW_HIDE, ewWaitUntilTerminated, Code);
  Log(Format('Camera helpers ended, powershell said %d', [Code]));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    EndCameraHelpers;
    RemoveUserInstall;
  end
  else if CurStep = ssPostInstall then
  begin
    AddCommandToPath;
    if WizardIsTaskSelected('hypervisor') then
      TurnOnHypervisor;
  end;
end;

// Where the user moved Androidbox's files to, if they did. Androidbox writes the folder into location.txt
function MovedDataFolder: String;
var
  Lines: TArrayOfString;
begin
  Result := '';
  if LoadStringsFromFile(ExpandConstant('{localappdata}\Androidbox\location.txt'), Lines) and
     (GetArrayLength(Lines) > 0) then
    Result := Trim(Lines[0]);
end;

// The emulator, its Android images, instances and profiles live outside the install folder.
// Keep them unless the user says otherwise, since the images take a long time to download again.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Data, Moved, Shown: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    EndCameraHelpers;
    RemoveCommandFromPath;
  end;
  if CurUninstallStep <> usPostUninstall then
    Exit;
  Data := ExpandConstant('{localappdata}\Androidbox');
  Moved := MovedDataFolder;
  if UninstallSilent or not DirExists(Data) then
    Exit;
  Shown := Data;
  if (Moved <> '') and DirExists(Moved) then
    Shown := Moved;
  if MsgBox('同时删除你的 Android 镜像 实例和档案吗 ' + #13#10 + #13#10 +
            Shown + #13#10 + #13#10 +
            '选择 否 可以保留它们 以后重新安装时继续使用',
            mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    if Moved <> '' then
      DelTree(Moved, True, True, True);
    DelTree(Data, True, True, True);
  end;
end;
