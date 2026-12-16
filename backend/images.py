import logging
import re

from backend.blob_storage import BlobStorageError

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = ('.jpeg', '.jpg', '.png', '.webp')
WINDOWS_INVALID_FILENAME_CHARACTERS = re.compile(r'[<>:"/\\|?*]')
INCHES_SUFFIX = re.compile(r'(?<=\d)in\b', re.IGNORECASE)


def index_item_images(storage, folder):
    """Map lower-cased image names to their blob names; no images are indexed if the folder cannot be listed."""
    if storage is None or not folder:
        return {}
    try:
        names = storage.list_files(folder)
    except BlobStorageError:
        logger.exception('Could not list catalog images in blob folder %s', folder)
        return {}
    images = {}
    for name in names:
        if name.casefold().endswith(IMAGE_EXTENSIONS):
            images.setdefault(name.casefold(), name)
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