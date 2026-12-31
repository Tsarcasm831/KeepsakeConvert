<div align="center">

<img src="docs/logo.svg" alt="" width="112" height="112">

# KeepsakeConvert

**Open old Microsoft Publisher files, and convert almost anything else, on your own computer**

[![Download](https://img.shields.io/badge/Download-ZIP-1f6f5c)](https://github.com/Tsarcasm831/KeepsakeConvert/archive/refs/heads/main.zip)
[![Windows 10 and 11](https://img.shields.io/badge/Windows-10%20and%2011-1f6f5c)](#get-started)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-d9683c)](LICENSE)

</div>

KeepsakeConvert is a free, open source file converter for Windows. Drop in documents, e-books, spreadsheets, pictures,
videos or music, pick a format, and save the result. Nothing is uploaded, and there is no account and no file limit to pay for.

It was made to rescue a grandmother's `.pub` files after
[Microsoft retired Publisher](https://support.microsoft.com/en-US/publisher/microsoft-publisher-will-no-longer-be-supported-after-october-2026)
in October 2026. You do not need Publisher or Microsoft Office.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshot-dark.png">
  <img src="docs/screenshot-light.png" alt="The KeepsakeConvert window with a Publisher newsletter, a Word document, a photo and a video, all converted" width="720">
</picture>
</div>

## What it does

- **Rescues Publisher files.** Turns `.pub` into PDF, Word, PowerPoint, pictures and more, and repairs what
  LibreOffice alone loses: text wrapped around pictures, linked columns, page numbers, cropping and rotation.
- **Converts nearly everything else.** More than 80 file types, from Word and PDF to MP4 and MP3. See [the full list](#formats).
- **Handles whole folders.** Up to 500 files at once, saved together as a zip.
- **Makes files smaller.** Shrinks PDFs, Office files, pictures, video and audio without changing their kind.
- **Reads scans.** English text in scanned pages and photos is recognized automatically.
- **Keeps your files private.** Every file is opened in a locked-down process that cannot read your other files.

## Get started

You need Windows 10 or 11 and an internet connection for the setup. So far it has been tested on Windows 11.
It does not run on a Mac or Linux.

1. [Download the ZIP](https://github.com/Tsarcasm831/KeepsakeConvert/archive/refs/heads/main.zip). Right-click it,
   choose **Extract All**, and put the folder where you want to keep it.
2. In that folder, right-click **setup.ps1** and choose **Run with PowerShell**. It asks before it installs
   LibreOffice, Calibre, Pandoc and Tesseract, and it never restarts the computer.
3. Double-click **KeepsakeConvert.bat**, then drop your files into the window.

Your original files are never changed. Working copies are deleted shortly after you close the window.

<details>
<summary>Add a desktop shortcut</summary>

Open PowerShell in the folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1 -Shortcut
```

</details>

## Formats

Most kinds convert to most others.

| Kind | Reads | Makes |
|---|---|---|
| Publisher | pub | everything below except video and audio |
| Documents | pdf, docx, doc, odt, rtf, txt, html, md, wps, wpd, pages, xps, tex and more | pdf, docx, doc, odt, rtf, txt, html, md, rst, tex, org |
| Spreadsheets | xlsx, xls, xlsm, ods, csv, tsv, numbers | xlsx, xls, ods, csv, tsv |
| Presentations | pptx, ppt, ppsx, pps, odp, key | pptx, ppt, odp |
| E-books | epub, mobi, azw3, azw, fb2, lit, pdb, cbz | epub, mobi, azw3, fb2 |
| Pictures | jpg, png, webp, gif, tiff, bmp, heic, avif, ico, psd, tga | jpg, png, webp, gif, tiff, bmp, avif, ico |
| Drawings | svg, vsd, vsdx, cdr, wmf, emf, eps, odg | svg, odg |
| Video | mp4, mov, mkv, webm, avi, wmv, flv, mpg, ts, 3gp, ogv, m4v | mp4, mov, mkv, webm, avi, wmv, mpg, gif, or just the sound |
| Audio | mp3, wav, m4a, aac, flac, ogg, opus, wma, aiff, amr | mp3, wav, m4a, aac, flac, ogg, opus, wma, aiff |

Visio, CorelDRAW, Apple iWork, Works, WordPerfect and AMR files are supported by the converters it uses, but have not been
tested here with real files.

## Questions

**How do I open a .pub file without Microsoft Publisher?**
Drop it into KeepsakeConvert and choose PDF to read or print it, or DOCX to edit the text in Word.

**Can it save as .pub?**
No. Only Publisher itself can write that format.

**Why does my text look a little different?**
The document probably uses a font this computer does not have. Install the font and convert the file again.

**Why is my PDF not perfect in Word?**
A PDF does not record paragraphs or tables, so the layout has to be guessed. If you have the original file, convert that instead.

**Which files are refused?**
Password-protected and copy-protected files, and files over 4 GB.

## Privacy and security

- The window talks to a small program that only your computer can reach, and only that window has the key to it.
- Links to outside pictures, scripts and macros are meant to be removed before a document is opened.
- Each file is opened by a separate, restricted process that cannot read your other files or change anything outside its
  own temporary folder.
- That process has no internet access either, **except in LibreOffice**. Windows cannot block it there without
  administrator rights, so a malicious document that took over LibreOffice could send itself out, but not your other files.
- A small log in `%LOCALAPPDATA%\KeepsakeConvert` records types of files only, never their names.

Found a security problem? See [CONTRIBUTING.md](CONTRIBUTING.md#security).

## Contributing

Bug reports are welcome, above all about Publisher files that come out wrong. [CONTRIBUTING.md](CONTRIBUTING.md) explains
how to report one without sharing anything private, and how to run the tests.

## Credits

KeepsakeConvert builds on [LibreOffice](https://www.libreoffice.org) and
[libmspub](https://wiki.documentfoundation.org/DLP/Libraries/libmspub), [Calibre](https://calibre-ebook.com),
[Pandoc](https://pandoc.org), [Tesseract](https://github.com/tesseract-ocr/tesseract), [FFmpeg](https://ffmpeg.org),
[PyMuPDF](https://github.com/pymupdf/PyMuPDF), [pdf2docx](https://github.com/ArtifexSoftware/pdf2docx) and
[Pillow](https://python-pillow.github.io). They are downloaded during setup and keep their own licenses.

It is an independent project, not connected with Microsoft. Microsoft and Publisher are trademarks of Microsoft.

## License

[GNU Affero General Public License v3.0](LICENSE). You can use, change and share it freely. If you share a changed version,
or run one as an online service, you have to share its source code under the same license.
