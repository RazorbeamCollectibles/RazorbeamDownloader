# Razorbeam Downloader

Razorbeam Downloader is a Windows desktop downloader that wraps gallery-dl,
yt-dlp, ffmpeg, and site-specific fallback logic behind one interface.

## Highlights

- Auto-download via clipboard (you can disable it)
- Extreme customizability (you can change the colors of every single UI element)
- Extreme versatility (compatible with almost all social media sites)
- All-in-one .exe for lazy people
- It just werks™ xdd

# Quick Start Guide
Pick any option, they all do the same thing:
- (easiest) Just click [here](https://github.com/RazorbeamCollectibles/RazorbeamDownloader/releases/download/v1.5.0/RazorbeamDownloader.exe)
- Go to [Releases](https://github.com/RazorbeamCollectibles/RazorbeamDownloader/releases), scroll to the bottom, and download any of the .zip files, unzip, and click "LaunchRazorbeamDownloader.bat"
- Click Code, Download ZIP, unzip, and click "LaunchRazorbeamDownloader.bat"

## Interface

### Downloads
![Main Window](docs/screenshots/RBDMain.png)

### Log
![Log](docs/screenshots/RBDLog.png)

### Options
![Options](docs/screenshots/RBDOptions.png)

## Releases

Release builds are published at:

```text
https://github.com/RazorbeamCollectibles/RazorbeamDownloader/releases
```

Use the packaged Windows build when available.

## Source Launch

Python 3.11+ is required.

For a source-based installation, extract the source archive and run:

```bat
LaunchRazorbeamDownloader.bat
```

Downloaded dependencies are installed under:

```text
%LOCALAPPDATA%\RazorbeamCollectibles\RazorbeamDownloader\dependencies
```

Source-runtime packages are installed with:

```bat
python scripts\install_runtime.py
```

The helper bootstraps UV automatically and prints package activity in 5% increments.

If launch or setup fails, the launcher writes:

```text
Desktop\Razorbeam Downloader launch failure.txt
```

The command window remains open so the failure can be read.

No administrator rights required. Delete the extracted source folder to remove the source installation.

## Manual Developer Run

```powershell
git clone https://github.com/RazorbeamCollectibles/RazorbeamDownloader.git
cd RazorbeamDownloader
python scripts\install_runtime.py
python app\app.py
```

## Building

Razorbeam Downloader is intended to be packageable with PyInstaller or a similar Python bundler. A typical build flow is:

```powershell
uv pip install --python python -r requirements.txt
uv pip install --python python pyinstaller
pyinstaller --noconsole --onefile --name RazorbeamDownloader --icon app\assets\razorbeam.ico --add-data "app\config.example.toml;." --add-data "app\assets;assets" --add-data "app\downloaders\http_toolkit_proxy_helper.js;downloaders" --add-data "app\downloaders\suno_capture.js;downloaders" app\app.py
```

Razorbeam Downloader populates its app-data dependency folder from internet sources on first launch.

## Configuration

Most user-facing settings are stored in:

```text
app\config.toml
```

Fresh installs create that private local file from `app\config.example.toml`.

Advanced users can edit presets directly in the `[presets]` section.

Example:

```toml
[presets]
best = "-f bv*[ext=mp4][vcodec^=avc]+ba[ext=m4a][acodec^=mp4a]/b[ext=mp4][vcodec^=avc][acodec^=mp4a]/bv*[ext=mp4][vcodec^=avc]+ba[ext=m4a]/b[ext=mp4][vcodec^=avc]/bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
mp4 = "-f bv*[ext=mp4][vcodec^=avc]+ba[ext=m4a][acodec^=mp4a]/b[ext=mp4][vcodec^=avc][acodec^=mp4a]/bv*[ext=mp4][vcodec^=avc]+ba[ext=m4a]/b[ext=mp4][vcodec^=avc]/bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
mp3 = "--extract-audio --audio-format mp3 --audio-quality 0"
```

## License

This project is released under the MIT License. See [LICENSE](LICENSE).