
#define MyAppName "Smart Image Compressor"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Fatima Zehra"

[Setup]
AppId={{8A54A9F2-4C23-4D68-9C1A-7A2B0C5F91E3}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}

DefaultDirName={localappdata}\Programs\Smart Image Compressor
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest

OutputDir=Release
OutputBaseFilename=SmartImageCompressor_Setup

SetupIconFile=app.ico
UninstallDisplayIcon={app}\Smart Image Compressor.exe

WizardStyle=modern
Compression=lzma2
SolidCompression=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; \
    Description: "Create a desktop shortcut"; \
    GroupDescription: "Additional shortcuts:"; \
    Flags: unchecked
    
[Files]
Source: "dist\Smart Image Compressor.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "app.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\Smart Image Compressor"; Filename: "{app}\Smart Image Compressor.exe"; IconFilename: "{app}\app.ico"
Name: "{userdesktop}\Smart Image Compressor"; Filename: "{app}\Smart Image Compressor.exe"; IconFilename: "{app}\app.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\Smart Image Compressor.exe"; \
    Description: "Launch Smart Image Compressor"; \
    Flags: nowait postinstall skipifsilent
