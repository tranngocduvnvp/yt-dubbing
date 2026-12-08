; Inno Setup - Windows installer (packaging/build.py runs iscc with /DAppVersion /DSourceDir /DOutDir)
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6C3C1E0B-5D7B-4A8E-9F1D-79D2B1C0A7E3}
AppName=ytdub
AppVersion={#AppVersion}
AppPublisher=ytdub
AppComments=Vietnamese voice-over for English YouTube videos
DefaultDirName={localappdata}\Programs\ytdub
DefaultGroupName=ytdub
PrivilegesRequired=lowest
OutputDir={#OutDir}
OutputBaseFilename=ytdub-{#AppVersion}-windows-setup
SetupIconFile={#SourcePath}\..\icon.ico
UninstallDisplayIcon={app}\ytdub.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\ytdub"; Filename: "{app}\ytdub.exe"
Name: "{group}\Uninstall ytdub"; Filename: "{uninstallexe}"
Name: "{autodesktop}\ytdub"; Filename: "{app}\ytdub.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ytdub.exe"; Description: "Launch ytdub"; Flags: nowait postinstall skipifsilent
