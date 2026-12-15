import tempfile
import unittest
from pathlib import Path

from backend.catalog import load_catalog


class CatalogTest(unittest.TestCase):
    def test_smartsheet_catalog_uses_item_names_and_material_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'smartsheet.csv'
            path.write_text(
                'SmartsheetRowID,Item,Size,Category,Type,Unit,Price,Active,Review Note,modified_item_name,MaterialID\n'
                '1.23E+15,Suit,3XL,PPE - General,Hand-out,box,$158.25,TRUE,,Suit (Size - 3XL) (box),PGE02\n'
                '1.24E+15,Old item,,PPE - General,Hand-out,ea,$1.00,FALSE,,Old item (ea),PGE03\n',
                encoding='utf-8',
            )
            catalog = load_catalog(path)
            self.assertEqual(len(catalog['products']), 1)
            product = catalog['products'][0]
            self.assertEqual(product['id'], 'PGE02')
            self.assertEqual(product['name'], 'Suit')
            self.assertEqual(product['category'], catalog['categories'][0]['id'])
            self.assertEqual(product['unit'], 'box')
            self.assertEqual(product['size'], '3XL')
            self.assertEqual(product['type'], 'Hand-out')
            self.assertEqual(product['price'], 158.25)

    def test_smartsheet_catalog_rejects_missing_or_duplicate_material_ids(self):
        header = 'Item,Size,Category,Type,Unit,Price,Active,Review Note,modified_item_name,MaterialID\n'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'smartsheet.csv'
            path.write_text(header + 'Suit,,PPE,Hand-out,box,10,TRUE,,Modified suit,\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                load_catalog(path)
            path.write_text(header + 'Suit,,PPE,Hand-out,box,10,TRUE,,Modified suit,ID1\nSuit,,PPE,Hand-out,box,10,TRUE,,Modified suit 2,ID1\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                load_catalog(path)

    def test_incomplete_secondary_and_duplicate_names(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'items.csv'
            path.write_text('Item,Category,Unit,Price,Secondary Unit,Price\nRemover,PPE,gallon,16.49,,82.45\nBlade,PPE,ea,3.15,pack,110.25\nBlade,PPE,ea,50.00,,\n', encoding='utf-8')
            catalog = load_catalog(path)
            self.assertEqual([product['price'] for product in catalog['products']], [16.49, 3.15, 110.25, 50.0])
            self.assertEqual(len({product['id'] for product in catalog['products']}), 4)
            self.assertEqual(len(catalog['warnings']), 2)

    def test_duplicate_price_headers_and_options(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'items.csv'
            path.write_text('Item,Category,Unit,Price,Secondary Unit,Price\nGlasses,PPE, pair,$1.30,box,$15.60\nRespirator,PPE,ea,,,\nZero,PPE,ea,0,,\n', encoding='utf-8')
            catalog = load_catalog(path)
            products = catalog['products']
            self.assertEqual([(item['unit'], item['price'], item['free']) for item in products], [('pair', 1.3, False), ('box', 15.6, False), ('ea', None, True), ('ea', 0.0, False)])
            self.assertEqual(len(catalog['categories']), 1)
            self.assertEqual(len({item['id'] for item in products}), 4)

    def test_bad_price_is_not_silently_free(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'items.csv'
            path.write_text('Item,Category,Unit,Price,Secondary Unit,Price\nItem,PPE,ea,unknown,,\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                load_catalog(path)