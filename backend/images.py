import re
from pathlib import Path

IMAGE_EXTENSIONS = ('.jpeg', '.jpg', '.png', '.webp')
WINDOWS_INVALID_FILENAME_CHARACTERS = re.compile(r'[<>:"/\\|?*]')
INCHES_SUFFIX = re.compile(r'(?<=\d)in\b', re.IGNORECASE)


def index_item_images(directory):
    if not directory:
        return {}
    folder = Path(directory)
    if not folder.is_dir():
        return {}
    images = {}
    for path in folder.iterdir():
        if path.is_file() and path.suffix.casefold() in IMAGE_EXTENSIONS:
            images.setdefault(path.name.casefold(), path.name)
    return images


def find_item_image(item_name, images):
    inches_name = INCHES_SUFFIX.sub('_', item_name)
    stems = (
        item_name,
        WINDOWS_INVALID_FILENAME_CHARACTERS.sub('_', item_name).rstrip(' .'),
        inches_name,
        WINDOWS_INVALID_FILENAME_CHARACTERS.sub('_', inches_name).rstrip(' .'),
    )
    for stem in dict.fromkeys(stems):
        for extension in IMAGE_EXTENSIONS:
            filename = images.get(f'{stem}{extension}'.casefold())
            if filename:
                return filename
    return None