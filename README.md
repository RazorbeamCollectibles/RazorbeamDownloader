# Razorbeam Downloader

Razorbeam Downloader is a Windows desktop downloader that wraps gallery-dl,
yt-dlp, ffmpeg, and site-specific fallback logic behind one interface.

## Highlights

- Queue URLs from the clipboard or manually
- Download from many image, video, social, booru, and archive sites
- Manage cookies, filenames, colors, logs, throttling, and batch behavior from the UI
- Uses app-data dependency storage instead of bundling stale downloader engines
- It just werks™ xdd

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
%LOCALAPPDATA%\RazorbeamDownloader\dependencies
```

Source-runtime packages are installed with:

```bat
python scripts\install_runtime.py
```

The helper prints pip package activity and download progress in 5% increments.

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
python -m pip install --user -r requirements-runtime.txt
python app\app.py
```

## Building

Razorbeam Downloader is intended to be packageable with PyInstaller or a similar Python bundler. A typical build flow is:

```powershell
pip install -r requirements.txt
pip install pyinstaller
pyinstaller --noconsole --name RazorbeamDownloader app\app.py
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
best = "-f bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
mp4 = "-f bv*[vcodec^=avc]+ba[ext=m4a]/b"
mp3 = "--extract-audio --audio-format mp3 --audio-quality 0"
```

## License

This project is released under the MIT License. See [LICENSE](LICENSE).
