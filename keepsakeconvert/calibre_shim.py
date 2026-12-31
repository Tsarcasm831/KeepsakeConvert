"""Run by Calibre's own Python, inside the container.

Python gives temporary folders to the user alone, which locks a container out of
its own files. Folders made here simply follow the folder they are in.
"""
import os
import sys

_mkdir = os.mkdir


def mkdir(path, mode=0o777, **options):
    return _mkdir(path, 0o777, **options)


os.mkdir = mkdir
from calibre_extensions import winutil  # noqa: E402

_long = winutil.get_long_path_name


def get_long_path_name(path):
    """Spelling out a path means looking into the folders above it, which are closed. It is spelled out already."""
    try:
        return _long(path)
    except OSError:
        return path


winutil.get_long_path_name = get_long_path_name
from calibre.ebooks.conversion.cli import main  # noqa: E402

sys.exit(main(["ebook-convert", *sys.argv[1:]]))
