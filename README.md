# Manual Video Publisher

English | [简体中文](README.zh-CN.md)

![Workflow illustration, not a UI screenshot](docs/overview.svg)

Keep titles, descriptions and a local video checklist beside your browser. Copy text, open a video location and record that you manually uploaded it. This tool does not publish to social platforms.

## Features
- Import title/description TXT files and keep separate copy styles.
- Copy individual entries, mark text used and audit local usage.
- Import video-folder lists, scan supported video files and locate them in Explorer.
- Mark a completed upload by appending ____UPLOADED to the filename; undo is available.

## Requirements and quick start
Windows 10/11 and Python 3.11+ with Tkinter. No pip dependencies are needed for source execution or the unittest suite. Interface: Chinese.

Download and extract this repository's source, then open PowerShell in its directory.

```powershell
python run.py
```

Data defaults to %LOCALAPPDATA%/ManualVideoPublisher/publisher.sqlite3. To keep data in a chosen location, use python run.py --db "local-state/publisher.sqlite3". The public edition uses a separate data directory.

## User guide
1. Import titles: one nonempty line per title. Import descriptions: a blank line separates entries.
2. Import a folder-list TXT: one video-folder path per line; blank lines and # comments are ignored.
3. Copy text and upload the selected video yourself in your browser.
4. Only after the platform confirms success, mark the video uploaded. This renames the local file; the tool cannot verify the platform receipt.

## Limitations
Not a browser bot or social-platform API client. Mock adapters in the source are test scaffolding, not real publishing integrations. Upload marking renames files and may affect external references; use the undo action when needed.

## Data and privacy
The desktop workflow is local. No accounts, credentials, publishing histories, copy libraries or videos are distributed. Do not commit a database created during use.

## Tests
```powershell
$env:PYTHONPATH = "$PWD/src"
python -m unittest discover -s tests -v
```

Release verification: 45 tests passed, including data migration, copy handling and desktop contracts. Automated tests are not a claim of complete manual acceptance on every computer.

## Introduction and contributions
See the ready-to-use [bilingual project introduction](docs/INTRODUCTION.md). Use fictional reproductions when reporting issues; never attach real media, credentials, databases or private logs.

## License
Original tool code is released under the [MIT License](LICENSE). External dependencies retain their own licenses; see [third-party notices](THIRD_PARTY_NOTICES.md).
