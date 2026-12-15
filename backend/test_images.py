import tempfile
import unittest
from pathlib import Path

from backend.images import find_item_image, index_item_images


class ImageLookupTest(unittest.TestCase):
    def test_exact_name_case_insensitive_and_extensions(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / 'Cut Resistant Sleeves.JPEG').write_bytes(b'image')
            (folder / 'Face Shield - Clear.webp').write_bytes(b'image')
            images = index_item_images(folder)
            self.assertEqual(find_item_image('Cut Resistant Sleeves', images), 'Cut Resistant Sleeves.JPEG')
            self.assertEqual(find_item_image('Face Shield - Clear', images), 'Face Shield - Clear.webp')
            self.assertIsNone(find_item_image('Missing Item', images))

    def test_windows_filename_characters_match_underscore_names(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / 'AFD - 12_ HEPA Filter.jpeg').write_bytes(b'image')
            (folder / 'Anchor Point - Spring Loaded Concrete Anchor (Drill with 3_4_ Bit).jpeg').write_bytes(b'image')
            images = index_item_images(folder)
            self.assertEqual(find_item_image('AFD - 12" HEPA Filter', images), 'AFD - 12_ HEPA Filter.jpeg')
            self.assertEqual(
                find_item_image('Anchor Point - Spring Loaded Concrete Anchor (Drill with 3/4in Bit)', images),
                'Anchor Point - Spring Loaded Concrete Anchor (Drill with 3_4_ Bit).jpeg',
            )