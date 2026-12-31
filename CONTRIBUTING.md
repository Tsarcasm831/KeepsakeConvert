# Contributing

## Report a problem

[Open an issue](https://github.com/Tsarcasm831/KeepsakeConvert/issues) and say what you converted, what you converted it
to, and what went wrong.

**Do not attach private documents.** Issues are public. If you can, make a small new file that shows the same problem, or
describe it with a screenshot that hides anything personal.

## Security

Please do not open a public issue for a security problem. Use **Report a vulnerability** on the
[Security page](https://github.com/Tsarcasm831/KeepsakeConvert/security) instead.

## How it works

| File | What it does |
|---|---|
| `keepsakeconvert/convert.py` | Plans the route from one format to another |
| `keepsakeconvert/pubfix.py` | Repairs what LibreOffice's Publisher import loses |
| `keepsakeconvert/sandbox.py` | Runs each converter in a restricted process |
| `keepsakeconvert/media.py`, `shrink.py` | Video, audio and making files smaller |
| `keepsakeconvert/server.py`, `web/` | The window |

## Run the tests

Run `setup.ps1` first. Then, in PowerShell:

```powershell
runtime\python -m pip install --require-hashes -r requirements-dev.lock
runtime\python -m pytest
```

To try every conversion for real, make the sample files and then run each group:

```powershell
runtime\python tests\matrix.py seeds work\m
runtime\python tests\matrix.py work\m libreoffice
runtime\python tests\matrix.py work\m calibre pandoc builtin tesseract
runtime\python tests\matrix.py work\m chains
runtime\python tests\media_matrix.py work\media
```

By sending a change you agree to share it under this project's [license](LICENSE).
