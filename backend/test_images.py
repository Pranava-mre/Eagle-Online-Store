import unittest

from backend.blob_test_support import make_storage
from backend.images import find_item_image, index_item_images


class ImageLookupTest(unittest.TestCase):
    def setUp(self):
        self.storage, self.container = make_storage()

    def test_exact_name_case_insensitive_and_extensions(self):
        self.storage.write_bytes('images/Cut Resistant Sleeves.JPEG', b'image')
        self.storage.write_bytes('images/Face Shield - Clear.webp', b'image')
        self.storage.write_bytes('images/notes.txt', b'text')
        self.storage.write_bytes('images/nested/Hidden.jpeg', b'image')
        self.storage.write_bytes('other/Elsewhere.jpeg', b'image')
        images = index_item_images(self.storage, 'images')
        self.assertEqual(sorted(images.values()), ['Cut Resistant Sleeves.JPEG', 'Face Shield - Clear.webp'])
        self.assertEqual(find_item_image('Cut Resistant Sleeves', images), 'Cut Resistant Sleeves.JPEG')
        self.assertEqual(find_item_image('Face Shield - Clear', images), 'Face Shield - Clear.webp')
        self.assertIsNone(find_item_image('Missing Item', images))

    def test_windows_filename_characters_match_underscore_names(self):
        self.storage.write_bytes('images/AFD - 12_ HEPA Filter.jpeg', b'image')
        self.storage.write_bytes('images/Anchor Point - Spring Loaded Concrete Anchor (Drill with 3_4_ Bit).jpeg', b'image')
        images = index_item_images(self.storage, 'images')
        self.assertEqual(find_item_image('AFD - 12" HEPA Filter', images), 'AFD - 12_ HEPA Filter.jpeg')
        self.assertEqual(
            find_item_image('Anchor Point - Spring Loaded Concrete Anchor (Drill with 3/4in Bit)', images),
            'Anchor Point - Spring Loaded Concrete Anchor (Drill with 3_4_ Bit).jpeg',
        )

    def test_unavailable_storage_yields_no_images(self):
        self.container.unavailable = True
        with self.assertLogs('backend.images', level='ERROR'):
            self.assertEqual(index_item_images(self.storage, 'images'), {})