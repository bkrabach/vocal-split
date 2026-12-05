; Per-user install, no administrator elevation, unsigned development build.
#ifndef AppVersion
  #define AppVersion "0.2.2"
#endif
#ifndef SourceDir
  #error SourceDir must name the verified PyInstaller output
#endif
#ifndef OutputDir
  #error OutputDir must name the artifact folder
#endif
[Setup]
AppId={{9D7F36D3-66CB-4946-9434-F60C7D6F4388}
AppName=Vocal Split
AppVersion={#AppVersion}
AppPublisher=Vocal Split contributors
DefaultDirName={localappdata}\Programs\Vocal Split
DefaultGroupName=Vocal Split
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=VocalSplit-{#AppVersion}-windows-x64-setup
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\Vocal Split.exe
CloseApplications=yes
RestartApplications=no
WizardStyle=modern
InfoBeforeFile={#SourceDir}\_internal\notices\BUILD-INFO.txt
[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{group}\Vocal Split"; Filename: "{app}\Vocal Split.exe"
Name: "{autodesktop}\Vocal Split"; Filename: "{app}\Vocal Split.exe"; Tasks: desktopicon
[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
[Run]
Filename: "{app}\Vocal Split.exe"; Description: "Open Vocal Split"; Flags: nowait postinstall skipifsilent
; User songs, review data, and Codex credentials are deliberately NOT uninstalled.