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
VersionInfoVersion={#AppVersion}.0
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

[Languages]
; 汉化版：安装向导的简体中文语言文件取自 Inno Setup 官方仓库 is-6_7_1 标签的
; Files/Languages/Unofficial/ChineseSimplified.isl(CI 用的 6.7.1 还没把它列为自带语言)
Name: "chinesesimp"; MessagesFile: "installer\ChineseSimplified.isl"

[Messages]
WelcomeLabel1=在电脑上运行 Android。%n没有广告。
WelcomeLabel2=Androidbox 用你的显卡运行 Google 官方的 Android 模拟器，带 Google Play、游戏键位，还能同时运行多个 Android。%n%n即将安装 Androidbox {#AppVersion}（汉化版）。Android 本身会在第一次打开时从 Google 下载。
LicenseLabel=Androidbox 是免费的开源软件，以下是它的许可协议。
SelectTasksLabel2=除了安装 Androidbox，还要让安装程序做些什么？
FinishedHeadingLabel=Androidbox 已就绪
FinishedLabelNoIcons=Androidbox 已安装。打开它并选择“下载并安装”来获取 Android。
FinishedLabel=Androidbox 已安装。从开始菜单打开它，并选择“下载并安装”来获取 Android。
FinishedRestartLabel=Windows 需要重启才能完成开启“Windows 虚拟机监控程序平台”，Android 运行需要它。现在重启吗？

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "hypervisor"; Description: "开启 Windows 虚拟机监控程序平台(没有它 Android 无法启动，需要重启)"; GroupDescription: "Windows："; Check: HypervisorOff

[Files]
Source: "dist\Androidbox\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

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
    SuppressibleMsgBox('Windows 没能开启“Windows 虚拟机监控程序平台”。第一次打开 Androidbox 时，' +
                       '它会告诉你如何手动开启。', mbInformation, MB_OK, IDOK);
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

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    RemoveUserInstall
  else if (CurStep = ssPostInstall) and WizardIsTaskSelected('hypervisor') then
    TurnOnHypervisor;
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
  if CurUninstallStep <> usPostUninstall then
    Exit;
  Data := ExpandConstant('{localappdata}\Androidbox');
  Moved := MovedDataFolder;
  if UninstallSilent or not DirExists(Data) then
    Exit;
  Shown := Data;
  if (Moved <> '') and DirExists(Moved) then
    Shown := Moved;
  if MsgBox('同时删除你的 Android 镜像、实例和档案吗？' + #13#10 + #13#10 +
            Shown + #13#10 + #13#10 +
            '选择“否”可以保留它们，以后重新安装时继续使用。',
            mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    if Moved <> '' then
      DelTree(Moved, True, True, True);
    DelTree(Data, True, True, True);
  end;
end;
