; DK 影片快筛 Windows 安装包脚本（Inno Setup 6）
#ifndef AppVersion
  #define AppVersion "2.0.0"
#endif

[Setup]
AppId={{9F4C7E2A-6B1D-4E8A-9C3F-2D7A5B8E1C04}
AppName=DK 影片快筛
AppVerName=DK 影片快筛 v{#AppVersion}
AppVersion={#AppVersion}
AppPublisher=DK Film Sieve
AppPublisherURL=https://github.com/xiaoxuan19911030-commits/dk-film-sieve
AppSupportURL=https://github.com/xiaoxuan19911030-commits/dk-film-sieve/issues
DefaultDirName={autopf}\DK影片快筛
DefaultGroupName=DK 影片快筛
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\DK影片快筛.exe
OutputDir=..\release
OutputBaseFilename=DK-Film-Sieve-Setup-v{#AppVersion}-win64
Compression=lzma2/normal
SolidCompression=yes
LZMAUseSeparateProcess=yes
CloseApplications=force
AppMutex=Local\DKFilmSieveDesktopMutex
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式（Create desktop shortcut）"; GroupDescription: "附加任务（Additional icons）:"

[Files]
Source: "..\dist\DK影片快筛\*"; DestDir: "{app}"; Excludes: "data\*"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "installed.flag"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\DK 影片快筛"; Filename: "{app}\DK影片快筛.exe"
Name: "{group}\卸载 DK 影片快筛"; Filename: "{uninstallexe}"
Name: "{autodesktop}\DK 影片快筛"; Filename: "{app}\DK影片快筛.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\DK影片快筛.exe"; Description: "立即启动 DK 影片快筛（Launch DK Film Sieve）"; Flags: nowait postinstall skipifsilent
