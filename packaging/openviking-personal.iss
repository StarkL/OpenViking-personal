; OpenViking 个人版 - Inno Setup 安装脚本
; 构建：scripts\build.ps1（会准备 build\runtime 与 build\dist\app，再调用 ISCC）

#define AppName "OpenViking Personal"
; 版本号唯一来源是 app\VERSION（程序界面也读它），升版只改那个文件
#define VersionFile FileOpen("..\app\VERSION")
#define AppVersion Trim(FileRead(VersionFile))
#expr FileClose(VersionFile)
; 运行时内容指纹，由 build.ps1 生成
#define RuntimeIdFile FileOpen("..\build\dist\runtime-id.txt")
#define RuntimeId Trim(FileRead(RuntimeIdFile))
#expr FileClose(RuntimeIdFile)
#define AppExe "OpenViking.exe"

[Setup]
AppId={{B8E2F4A1-7C3D-4E9B-A6F1-2D5C8B9E4A10}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=OpenViking Personal
SetupIconFile=..\assets\openviking.ico
DefaultDirName={autopf}\OpenVikingPersonal
DefaultGroupName={cm:AppDisplayName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=OpenViking-personal-setup-{#AppVersion}
#ifndef CompressionLevel
  #define CompressionLevel "lzma2/fast"
#endif
Compression={#CompressionLevel}
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=auto
DisableDirPage=no
UsePreviousAppDir=yes
UninstallDisplayName={cm:AppDisplayName}
; 安装目录需要可写（用户级安装，不请求管理员）
PrivilegesRequiredOverridesAllowed=dialog
; 升级时强制关闭占用安装目录文件的程序，且安装后不自动重启它们
CloseApplications=force
RestartApplications=no
; 修复选项只对本次安装生效，下次升级不沿用上次的勾选
UsePreviousTasks=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "chinesesimp"; MessagesFile: "ChineseSimplified.isl"

[CustomMessages]
english.AppDisplayName=OpenViking Personal
chinesesimp.AppDisplayName=OpenViking 个人版
english.RepairRuntime=Cleanly reinstall runtime (check if the app fails to start; takes longer)
chinesesimp.RepairRuntime=完整重装运行环境（程序打不开或运行异常时勾选，耗时较长）
english.UninstallShortcut=Uninstall OpenViking Personal
chinesesimp.UninstallShortcut=卸载 OpenViking 个人版
english.LaunchAfterInstall=Launch OpenViking Personal
chinesesimp.LaunchAfterInstall=启动 OpenViking 个人版
english.LangCode=en
chinesesimp.LangCode=zh

[Tasks]
Name: "repairruntime"; Description: "{cm:RepairRuntime}"; Flags: unchecked

[Files]
; 应用代码（desktop.py / server_manager.py / extra_agents.py / ui）
Source: "..\build\dist\app\*"; DestDir: "{app}\app"; Flags: recursesubdirs createallsubdirs ignoreversion
; 启动器
Source: "..\build\dist\OpenViking.exe"; DestDir: "{app}"; Flags: ignoreversion
; 便携运行时（Python + Node + 安装器引擎 + 离线插件包）
; 必须排在最后：整包连续压缩，只有后面没有别的文件时，跳过运行时才连解压也省掉
Source: "..\build\runtime\*"; DestDir: "{app}\runtime"; Flags: recursesubdirs createallsubdirs ignoreversion; Check: ShouldInstallRuntime

[Registry]
Root: HKCU; Subkey: "Software\OpenVikingPersonal"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"
Root: HKCU; Subkey: "Software\OpenVikingPersonal"; ValueType: string; ValueName: "Language"; ValueData: "{cm:LangCode}"

[Icons]
Name: "{group}\{cm:AppDisplayName}"; Filename: "{app}\OpenViking.exe"; WorkingDir: "{app}"; IconFilename: "{app}\app\assets\openviking.ico"
Name: "{userdesktop}\{cm:AppDisplayName}"; Filename: "{app}\OpenViking.exe"; WorkingDir: "{app}"; IconFilename: "{app}\app\assets\openviking.ico"
Name: "{group}\{cm:UninstallShortcut}"; Filename: "{uninstallexe}"

[Run]
Description: "{cm:LaunchAfterInstall}"; Filename: "{app}\OpenViking.exe"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\app"

[Code]
// 结束可执行文件位于安装目录下的残留进程（如退出托盘后遗留的 vikingbot.exe、python.exe、node.exe），
// 按路径前缀精确匹配，不会误杀其他位置的同名进程
procedure KillProcessesUnderAppDir;
var
  ResultCode: Integer;
  Command: String;
begin
  Command := '-NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | ' +
    'Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith(''' + ExpandConstant('{app}') + '\'', ''OrdinalIgnoreCase'') } | ' +
    'ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"';
  Exec('powershell.exe', Command, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

var
  // 已装的运行时与安装包内一致，本次可以跳过
  IsRuntimeCurrent: Boolean;

// 指纹文件内容为「运行时指纹 版本号」，整个安装成功后才写入
function RuntimeIdPath: String;
begin
  Result := ExpandConstant('{app}\runtime\runtime-id.txt');
end;

// 版本号也要对得上：装回过旧版安装包时运行时已被覆盖，但指纹文件还在
function InstalledRuntimeMatches: Boolean;
var
  RuntimeRecord, InstalledVersion: AnsiString;
begin
  Result := LoadStringFromFile(RuntimeIdPath, RuntimeRecord)
    and LoadStringFromFile(ExpandConstant('{app}\app\VERSION'), InstalledVersion)
    and (String(RuntimeRecord) = '{#RuntimeId} ' + Trim(String(InstalledVersion)))
    and FileExists(ExpandConstant('{app}\runtime\python\python.exe'));
end;

function ShouldInstallRuntime: Boolean;
begin
  Result := not IsRuntimeCurrent;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if DirExists(ExpandConstant('{app}\runtime')) then
    KillProcessesUnderAppDir;
  IsRuntimeCurrent := InstalledRuntimeMatches and not WizardIsTaskSelected('repairruntime');
  // 先删指纹：安装中途取消或失败时，下次会完整安装
  DeleteFile(RuntimeIdPath);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    SaveStringToFile(RuntimeIdPath, '{#RuntimeId} {#AppVersion}', False);
end;
