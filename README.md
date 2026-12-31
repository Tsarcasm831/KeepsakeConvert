# KeepsakeConvert

Converts documents, e-books, spreadsheets, presentations, pictures, videos and music on your own computer, and makes
them smaller. Nothing is uploaded.
It was made to rescue Microsoft Publisher (`.pub`) files now that Microsoft has retired Publisher.

## Use it

1. Double-click **KeepsakeConvert.bat**.
2. Drop files or whole folders into the window, up to 500 at once. It recognizes each file and suggests what to convert it to.
3. Pick a format, press **Convert**, then **Save**.

Your original files are never changed. The working copies are deleted shortly after you close the window.

## Set it up on another computer

You need Windows 10 or 11. Right-click **setup.ps1** and choose **Run with PowerShell**. It asks before installing
LibreOffice, Calibre, Pandoc and Tesseract, puts private copies of Python and FFmpeg in this folder, and never restarts the computer.
For a desktop shortcut, run `powershell -ExecutionPolicy Bypass -File setup.ps1 -Shortcut`.

## What it converts

| Kind | Reads | Makes |
|---|---|---|
| Publisher | pub | everything below |
| Documents | pdf, docx, doc, odt, rtf, txt, html, md, wps, wpd, pages, xps, tex and more | pdf, docx, doc, odt, rtf, txt, html, md, rst, tex, org |
| Spreadsheets | xlsx, xls, xlsm, ods, csv, tsv, numbers | xlsx, xls, ods, csv, tsv |
| Presentations | pptx, ppt, ppsx, pps, odp, key | pptx, ppt, odp |
| E-books | epub, mobi, azw3, azw, fb2, lit, pdb, cbz | epub, mobi, azw3, fb2 |
| Pictures | jpg, png, webp, gif, tiff, bmp, heic, avif, ico, psd, tga | jpg, png, webp, gif, tiff, bmp, avif, ico |
| Drawings | svg, vsd, vsdx, cdr, wmf, emf, eps, odg | svg, odg |
| Video | mp4, mov, mkv, webm, avi, wmv, flv, mpg, ts, 3gp, ogv, m4v | mp4, mov, mkv, webm, avi, wmv, mpg, gif, or just the sound |
| Audio | mp3, wav, m4a, aac, flac, ogg, opus, wma, aiff, amr | mp3, wav, m4a, aac, flac, ogg, opus, wma, aiff |

**Make smaller** keeps the kind of file and shrinks what is in it: PDF, Word, Excel, PowerPoint, OpenDocument, EPUB,
pictures, video and audio. Settings has a stronger level. Text is never touched.

Most kinds convert to most others. Scans and photos of text are read automatically.

## Limits

- No program other than Publisher can write `.pub` files, so they can only be read.
- Fonts that are not on this computer are replaced, which can move line breaks. Install the missing font and convert again.
- PDF to Word has to guess at the layout. If you have the original file, convert that instead.
- Password-protected and copy-protected files are refused.
- Files can be up to 4 GB. Long videos take a while.

## How it stays private

The window talks to a small program that only this computer can reach, and only that window has the key to it.
Links to outside pictures, scripts and macros are taken out of a document before it is opened.

Every document is opened by a separate, restricted process that cannot read your other files or change anything outside
its own temporary folder. For all converters except LibreOffice, that process has no network access either. Windows offers
no way to do the same for LibreOffice without administrator rights, so a document that managed to take over LibreOffice
could send itself out, but none of your other files.

A small log in `%LOCALAPPDATA%\KeepsakeConvert` records refusals, conversions and deletions by type only, never a file name.

## For developers

Publisher files go through LibreOffice, then `keepsakeconvert/pubfix.py` repairs what its importer loses: text wrapping,
page numbers, picture cropping and rotation, line breaks, linked columns. `keepsakeconvert/convert.py` plans every other route.

    runtime\python -m pip install --require-hashes -r requirements-dev.lock
    runtime\python -m pytest                                 # tests
    runtime\python tests\matrix.py seeds work\m              # then try every conversion for real:
    runtime\python tests\matrix.py work\m libreoffice
    runtime\python tests\matrix.py work\m calibre pandoc builtin tesseract
    runtime\python tests\matrix.py work\m chains
    runtime\python tests\media_matrix.py work\media
