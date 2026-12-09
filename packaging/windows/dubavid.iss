; Inno Setup - Windows installer (packaging/build.py runs iscc with /DAppVersion /DSourceDir /DOutDir)
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6C3C1E0B-5D7B-4A8E-9F1D-79D2B1C0A7E3}
AppName=dubAvid
AppVersion={#AppVersion}
AppPublisher=dubAvid
AppComments=dubAvid - dub any video into Vietnamese
DefaultDirName={localappdata}\Programs\dubAvid
DefaultGroupName=dubAvid
PrivilegesRequired=lowest
OutputDir={#OutDir}
OutputBaseFilename=dubavid-{#AppVersion}-windows-setup
SetupIconFile={#SourcePath}\..\icon.ico
UninstallDisplayIcon={app}\dubavid.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; ban cu ten ytdub
Type: filesandordirs; Name: "{localappdata}\Programs\ytdub"
Type: filesandordirs; Name: "{userprograms}\ytdub"
Type: files; Name: "{autodesktop}\ytdub.lnk"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\dubAvid"; Filename: "{app}\dubavid.exe"
Name: "{group}\Uninstall dubAvid"; Filename: "{uninstallexe}"
Name: "{autodesktop}\dubAvid"; Filename: "{app}\dubavid.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\dubavid.exe"; Description: "Launch dubAvid"; Flags: nowait postinstall skipifsilent
