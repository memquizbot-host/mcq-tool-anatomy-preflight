#ifndef AppSource
  #error AppSource is required
#endif
#ifndef OutputRoot
  #error OutputRoot is required
#endif
[Setup]
AppId={{6207F2D8-73D8-42D0-9A39-4B9E2BB54949}
AppName=Book-grounded MCQ Desktop
AppVersion=0.1.0
DefaultDirName={localappdata}\Programs\Book-grounded MCQ Desktop
DefaultGroupName=Book-grounded MCQ Desktop
OutputDir={#OutputRoot}
OutputBaseFilename=MCQDesk-Setup-x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.22000
PrivilegesRequired=lowest
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\MCQDesk.exe
[Files]
Source: "{#AppSource}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{autoprograms}\Book-grounded MCQ Desktop"; Filename: "{app}\MCQDesk.exe"
[Run]
Filename: "{app}\MCQDesk.exe"; Description: "Open Book-grounded MCQ Desktop"; Flags: nowait postinstall skipifsilent
