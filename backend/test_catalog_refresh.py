import csv
import io
import threading
import unittest
from unittest.mock import patch

import requests

from backend.app import create_app
from backend.blob_storage import BlobConflictError
from backend.blob_test_support import make_storage
from backend.catalog_refresh import (
    MAX_SHEET_COLUMNS,
    CatalogRefresher,
    append_csv_rows,
    clean_filename,
    extract_catalog_records,
    generate_modified_item_name,
)
from backend.smartsheet import SmartsheetClient, SmartsheetError

SHEET_ONE = '1134584038379396'
SHEET_TWO = '22219402203012'
CATALOG_BLOB = 'smartsheet_catalog_modified.csv'
MAPPING_BLOB = 'permanent_material_mapping.csv'
FOLDER = 'Catalog_Images'
HEADER = 'SmartsheetRowID,Item,Category,Category Codes,Category Codes Numbered Helper,MaterialID,Type,Size,Unit,Price,Active,Review Note,Row ID,Seq Number,modified_item_name'
TITLES = ['Item', 'Category', 'Category Codes', 'Category Codes Numbered Helper', 'Category Codes Numbered', 'Type', 'Size', 'Unit', 'Price', 'Active', 'Review Note', 'Row ID', 'Seq Number']
COLUMN_IDS = {title: 1000 + number for number, title in enumerate(TITLES)}


def sheet_row(row_id, item, material_id, unit='pair', size='', category='PPE - General', price=1.3):
    values = {
        'Item': item, 'Category': category, 'Category Codes': 'PGE', 'Category Codes Numbered Helper': material_id,
        'Category Codes Numbered': material_id, 'Type': 'Hand-out', 'Size': size or None, 'Unit': unit, 'Price': price,
        'Active': True, 'Review Note': None, 'Row ID': float(row_id % 1000), 'Seq Number': float(row_id % 1000),
    }
    cells = []
    for title, value in values.items():
        cell = {'columnId': COLUMN_IDS[title], 'value': value}
        if title == 'Price' and value is not None:
            cell['displayValue'] = f'${value:.2f}'
        cells.append(cell)
    return {'id': row_id, 'cells': cells}


def csv_line(row_id, item, material_id, unit='pair', size=''):
    return f'{row_id},{item},PPE - General,PGE,{material_id},{material_id},Hand-out,{size},{unit},$1.30,True,,{row_id % 1000},{row_id % 1000},{generate_modified_item_name(item, size, unit)}\r\n'


class FakeSmartsheet:
    instances = 0

    def __init__(self, rows, transaction_titles=()):
        self.sheet = {'columns': [{'id': COLUMN_IDS[title], 'title': title, 'index': index} for index, title in enumerate(TITLES)], 'rows': rows}
        self.columns = [{'id': 500 + number, 'title': title, 'index': number} for number, title in enumerate(transaction_titles)]
        self.attachments = {}
        self.files = {}
        self.created = []
        self.fail_create_for = set()
        self.fail_download = False
        self.requests = []
        self.next_column_id = FakeSmartsheet.instances * 1000 + 9000
        FakeSmartsheet.instances += 1

    def get_sheet(self, sheet_id):
        self.requests.append(('get_sheet', sheet_id))
        return self.sheet

    def get_columns(self, sheet_id):
        self.requests.append(('get_columns', sheet_id))
        return list(self.columns)

    def create_column(self, sheet_id, title, index, width=150):
        if title in self.fail_create_for:
            raise SmartsheetError('column rejected')
        self.next_column_id += 1
        column = {'id': self.next_column_id, 'title': title, 'index': index}
        self.columns.append(column)
        self.created.append((sheet_id, title, index))
        return column

    def get_row_attachments(self, sheet_id, row_id):
        return self.attachments.get(int(row_id), [])

    def get_attachment(self, sheet_id, attachment_id):
        return {'id': attachment_id, 'url': f'https://files.example/{attachment_id}?signature=secret'}

    def download(self, url):
        if self.fail_download:
            raise SmartsheetError('The attachment download failed (500).')
        return self.files[url.split('/')[-1].split('?')[0]]


def attachment(attachment_id, name='photo.jpeg', mime='image/jpeg', kind='FILE'):
    return {'id': attachment_id, 'name': name, 'mimeType': mime, 'attachmentType': kind}


class RefreshTestCase(unittest.TestCase):
    def setUp(self):
        self.storage, self.container = make_storage('prefix')
        self.storage.write_bytes(CATALOG_BLOB, (HEADER + '\r\n' + csv_line(1, 'Glasses - Clear', 'PGE - 001')).encode('utf-8-sig'))
        self.storage.write_bytes(MAPPING_BLOB, f'SheetID_SS,ColumnID_SS,Column_name_SS,MaterialID\r\n{SHEET_ONE},111,Glasses - Clear (pair),PGE - 001\r\n'.encode('utf-8-sig'))
        self.existing = sheet_row(1, 'Glasses - Clear', 'PGE - 001')

    def refresher(self, client):
        return CatalogRefresher(self.storage, client, '555', [SHEET_ONE, SHEET_TWO], CATALOG_BLOB, MAPPING_BLOB, FOLDER)

    def catalog_rows(self):
        return list(csv.DictReader(io.StringIO(self.storage.read_text(CATALOG_BLOB), newline='')))

    def mapping_rows(self):
        return list(csv.DictReader(io.StringIO(self.storage.read_text(MAPPING_BLOB), newline='')))

    def images(self):
        return sorted(self.storage.list_files(FOLDER))


class CatalogRefreshTest(RefreshTestCase):
    def test_no_new_items_changes_nothing(self):
        before = self.container.blobs.copy()
        client = FakeSmartsheet([self.existing])
        result = self.refresher(client).run()
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['summary']['new_items_identified'], 0)
        self.assertEqual(result['processed_items'], [])
        self.assertEqual(self.container.blobs, before)
        self.assertEqual(client.created, [])

    def test_single_new_item_with_attachment(self):
        client = FakeSmartsheet([self.existing, sheet_row(2, 'Gloves - Grey Nylon (Thin Ones)', 'PGE - 002', size='XXL')])
        client.attachments[2] = [attachment(77, 'IMG_1.JPG')]
        client.files['77'] = b'image-bytes'
        before = self.container.blobs[f'prefix/{CATALOG_BLOB}']
        result = self.refresher(client).run()
        self.assertEqual(result['status'], 'success')
        item = result['processed_items'][0]
        self.assertEqual(item['modified_item_name'], 'Gloves - Grey Nylon (Thin Ones) (Size - XXL) (pair)')
        self.assertEqual((item['column_status'], item['mapping_status'], item['catalog_status'], item['attachments_uploaded']), ('created', 'created', 'created', 1))
        self.assertEqual(client.created, [(SHEET_TWO, 'Gloves - Grey Nylon (Thin Ones) (Size - XXL) (pair)', 13)])
        self.assertEqual(self.mapping_rows()[-1], {'SheetID_SS': SHEET_TWO, 'ColumnID_SS': str(item['column_id']), 'Column_name_SS': item['modified_item_name'], 'MaterialID': 'PGE - 002'})
        new_row = self.catalog_rows()[-1]
        self.assertEqual((new_row['SmartsheetRowID'], new_row['MaterialID'], new_row['Price'], new_row['Active'], new_row['modified_item_name']), ('2', 'PGE - 002', '$1.30', 'True', item['modified_item_name']))
        self.assertEqual(self.images(), ['Gloves - Grey Nylon (Thin Ones).JPG'])
        self.assertEqual(self.storage.read_bytes(f'{FOLDER}/Gloves - Grey Nylon (Thin Ones).JPG'), b'image-bytes')
        # Existing rows keep their exact bytes, BOM and line endings.
        after = self.container.blobs[f'prefix/{CATALOG_BLOB}']
        self.assertTrue(after.startswith(before.rstrip(b'\r\n') + b'\r\n'))
        self.assertTrue(after.startswith(b'\xef\xbb\xbf'))
        self.assertNotIn(b'\n', after.replace(b'\r\n', b''))
        self.assertEqual(result['summary']['attachments_found'], 1)

    def test_multiple_items_keep_order_and_identical_names_get_distinct_columns_and_images(self):
        rows = [self.existing] + [sheet_row(10 + number, 'Gloves - Nitrile', f'PGE - 01{number}', size=size) for number, size in enumerate(['M', 'L', 'XL'])]
        client = FakeSmartsheet(rows)
        for number in range(3):
            client.attachments[10 + number] = [attachment(100 + number, 'a.jpeg')]
            client.files[str(100 + number)] = f'image-{number}'.encode()
        result = self.refresher(client).run()
        self.assertEqual(result['summary']['items_synchronized'], 3)
        self.assertEqual([(title, index) for _sheet, title, index in client.created], [
            ('Gloves - Nitrile (Size - M) (pair)', 13), ('Gloves - Nitrile (Size - L) (pair)', 14), ('Gloves - Nitrile (Size - XL) (pair)', 15)])
        self.assertEqual(len({row['MaterialID'] for row in self.mapping_rows()}), 4)
        self.assertEqual(self.images(), ['Gloves - Nitrile.jpeg', 'Gloves - Nitrile_2.jpeg', 'Gloves - Nitrile_3.jpeg'])
        self.assertEqual(self.storage.read_bytes(f'{FOLDER}/Gloves - Nitrile_3.jpeg'), b'image-2')
        # Re-running does not duplicate anything.
        self.assertEqual(self.refresher(client).run()['summary']['new_items_identified'], 0)
        self.assertEqual(self.images(), ['Gloves - Nitrile.jpeg', 'Gloves - Nitrile_2.jpeg', 'Gloves - Nitrile_3.jpeg'])

    def test_multiple_attachments_and_existing_images_are_not_overwritten(self):
        self.storage.write_bytes(f'{FOLDER}/Safety Glasses.jpeg', b'older-image')
        client = FakeSmartsheet([self.existing, sheet_row(2, 'Safety Glasses', 'PGE - 002'), sheet_row(3, 'Hard Hat', 'PGE - 003')])
        client.attachments[2] = [attachment(21, 'one.png', 'image/png'), attachment(22, 'two.png', 'image/png'), attachment(23, 'link', kind='LINK')]
        client.attachments[3] = [attachment(31, 'hat.webp', 'image/webp'), attachment(32, 'spec.pdf', 'application/pdf')]
        client.files.update({'21': b'1', '22': b'2', '31': b'3', '32': b'4'})
        result = self.refresher(client).run()
        self.assertEqual(self.storage.read_bytes(f'{FOLDER}/Safety Glasses.jpeg'), b'older-image')
        self.assertEqual(self.images(), ['Hard Hat.webp', 'Hard Hat_2.pdf', 'Safety Glasses.jpeg', 'Safety Glasses.png', 'Safety Glasses_2.png'])
        self.assertEqual(self.container.blobs['prefix/Catalog_Images/Hard Hat_2.pdf'], b'4')
        glasses = result['processed_items'][0]
        self.assertEqual((glasses['attachments_found'], glasses['attachments_uploaded'], glasses['attachments_skipped']), (3, 2, 1))
        self.assertEqual(result['summary']['attachments_uploaded'], 4)

    def test_item_without_attachments_still_synchronizes(self):
        result = self.refresher(FakeSmartsheet([self.existing, sheet_row(2, 'Hard Hat', 'PGE - 002', unit='ea')])).run()
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['summary']['attachments_found'], 0)
        self.assertEqual(self.images(), [])

    def test_existing_transaction_column_is_reused(self):
        client = FakeSmartsheet([self.existing, sheet_row(2, 'Hard Hat', 'PGE - 002', unit='ea')], transaction_titles=['Hard Hat (EA)'])
        result = self.refresher(client).run()
        self.assertEqual(client.created, [])
        self.assertEqual((result['processed_items'][0]['column_status'], result['processed_items'][0]['column_id']), ('reused', '500'))
        self.assertEqual(self.mapping_rows()[-1]['ColumnID_SS'], '500')

    def test_duplicate_material_ids_are_rejected(self):
        rows = [self.existing, sheet_row(2, 'Other', 'PGE - 001'), sheet_row(3, 'Dup A', 'PGE - 009'), sheet_row(4, 'Dup B', 'PGE - 009'), sheet_row(5, 'Fine', 'PGE - 010')]
        client = FakeSmartsheet(rows)
        result = self.refresher(client).run()
        self.assertEqual(result['status'], 'partial_success')
        self.assertEqual([item['status'] for item in result['processed_items']], ['failed', 'failed', 'failed', 'success'])
        self.assertIn('already exists', result['errors'][0]['message'])
        self.assertIn('more than one new', result['errors'][1]['message'])
        self.assertEqual([title for _sheet, title, _index in client.created], ['Fine (pair)'])
        self.assertEqual([row['MaterialID'] for row in self.catalog_rows()], ['PGE - 001', 'PGE - 010'])

    def test_missing_required_values_are_reported(self):
        result = self.refresher(FakeSmartsheet([self.existing, sheet_row(2, 'No unit', 'PGE - 002', unit=None)])).run()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('Unit', result['errors'][0]['message'])

    def test_insufficient_capacity_fails_without_creating_columns(self):
        client = FakeSmartsheet([self.existing, sheet_row(2, 'Hard Hat', 'PGE - 002')], transaction_titles=[f'Column {number}' for number in range(MAX_SHEET_COLUMNS)])
        result = self.refresher(client).run()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('no room', result['errors'][0]['message'])
        self.assertEqual(client.created, [])
        self.assertEqual(len(self.catalog_rows()), 1)
        self.assertEqual(len(self.mapping_rows()), 1)

    def test_partial_failure_is_retried_without_duplicates(self):
        client = FakeSmartsheet([self.existing, sheet_row(2, 'Item A', 'PGE - 002'), sheet_row(3, 'Item B', 'PGE - 003'), sheet_row(4, 'Item C', 'PGE - 004')])
        client.attachments[3] = [attachment(33, 'b.jpeg')]
        client.files['33'] = b'b'
        client.fail_create_for = {'Item A (pair)'}
        client.fail_download = True
        first = self.refresher(client).run()
        self.assertEqual(first['status'], 'partial_success')
        self.assertEqual([(item['material_id'], item['status'], item.get('stage')) for item in first['processed_items']],
                         [('PGE - 002', 'failed', 'column'), ('PGE - 003', 'failed', 'attachments'), ('PGE - 004', 'success', None)])
        # Item B's column and mapping exist but it is not in the catalog yet.
        self.assertEqual([row['MaterialID'] for row in self.catalog_rows()], ['PGE - 001', 'PGE - 004'])
        self.assertEqual(sorted(row['MaterialID'] for row in self.mapping_rows()), ['PGE - 001', 'PGE - 003', 'PGE - 004'])
        self.assertNotIn('secret', str(first))

        client.fail_create_for = set()
        client.fail_download = False
        second = self.refresher(client).run()
        self.assertEqual(second['status'], 'success')
        by_material = {item['material_id']: item for item in second['processed_items']}
        self.assertEqual((by_material['PGE - 003']['column_status'], by_material['PGE - 003']['mapping_status']), ('reused', 'existing'))
        self.assertEqual(by_material['PGE - 002']['column_status'], 'created')
        self.assertEqual(sorted(title for _sheet, title, _index in client.created), ['Item A (pair)', 'Item B (pair)', 'Item C (pair)'])
        self.assertEqual(sorted(row['MaterialID'] for row in self.catalog_rows()), ['PGE - 001', 'PGE - 002', 'PGE - 003', 'PGE - 004'])
        self.assertEqual(len(self.mapping_rows()), 4)
        self.assertEqual(self.images(), ['Item B.jpeg'])

    def test_failure_after_upload_does_not_upload_again(self):
        client = FakeSmartsheet([self.existing, sheet_row(2, 'Item A', 'PGE - 002')])
        client.attachments[2] = [attachment(41, 'a.jpeg')]
        client.files['41'] = b'a'
        with patch('backend.catalog_refresh.CatalogRefresher._append_catalog', side_effect=BlobConflictError('boom')):
            self.assertEqual(self.refresher(client).run()['status'], 'failed')
        self.assertEqual(self.images(), ['Item A.jpeg'])
        result = self.refresher(client).run()
        self.assertEqual((result['status'], result['summary']['attachments_uploaded'], result['summary']['attachments_skipped']), ('success', 0, 1))

    def test_changed_and_removed_catalog_rows_are_reported_not_modified(self):
        changed = sheet_row(1, 'Glasses - Clear', 'PGE - 001', unit='box')
        result = self.refresher(FakeSmartsheet([changed])).run()
        self.assertEqual(result['summary']['existing_items_changed'], 1)
        self.assertEqual(result['warnings']['existing_items_changed'][0]['changed_fields'], ['Unit'])
        result = self.refresher(FakeSmartsheet([])).run()
        self.assertEqual(result['warnings']['existing_items_missing_from_sheet'], ['1'])
        self.assertEqual(len(self.catalog_rows()), 1)

    def test_concurrent_csv_change_is_retried_with_etag(self):
        original_write = self.storage.write_bytes
        calls = []

        def write_after_other_writer(name, data, *args, **kwargs):
            if name == CATALOG_BLOB and not calls:
                calls.append(name)
                original_write(CATALOG_BLOB, self.storage.read_bytes(CATALOG_BLOB) + csv_line(9, 'Other writer', 'PGE - 099').encode())
            return original_write(name, data, *args, **kwargs)

        client = FakeSmartsheet([self.existing, sheet_row(2, 'Hard Hat', 'PGE - 002')])
        with patch.object(self.storage, 'write_bytes', side_effect=write_after_other_writer):
            self.assertEqual(self.refresher(client).run()['status'], 'success')
        self.assertEqual([row['MaterialID'] for row in self.catalog_rows()], ['PGE - 001', 'PGE - 099', 'PGE - 002'])

    def test_concurrent_appends_do_not_lose_rows(self):
        errors = []

        def add(number):
            try:
                append_csv_rows(self.storage, CATALOG_BLOB, ('SmartsheetRowID', 'MaterialID'), lambda _header, _rows: [{'SmartsheetRowID': str(100 + number), 'MaterialID': f'M{number}', 'Item': 'x'}], attempts=50)
            except Exception as error:  # pragma: no cover - reported below
                errors.append(error)

        threads = [threading.Thread(target=add, args=(number,)) for number in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.catalog_rows()), 9)


class HelperTest(unittest.TestCase):
    def test_modified_item_name(self):
        self.assertEqual(generate_modified_item_name('Glasses - Clear', None, 'pair'), 'Glasses - Clear (pair)')
        self.assertEqual(generate_modified_item_name('Gloves', ' XL ', 'pair'), 'Gloves (Size - XL) (pair)')
        self.assertEqual(generate_modified_item_name('Stinger', '', ''), 'Stinger')
        self.assertEqual(generate_modified_item_name(None, None, None), '')

    def test_clean_filename_matches_existing_images(self):
        self.assertEqual(clean_filename('Towmotor w/ Rotator Forks'), 'Towmotor w_ Rotator Forks')
        self.assertEqual(clean_filename('AFD - 12" HEPA Filter. '), 'AFD - 12_ HEPA Filter')
        self.assertEqual(clean_filename(''), 'Unnamed')

    def test_records_are_resolved_by_column_title(self):
        sheet = FakeSmartsheet([sheet_row(5, 'Stinger', 'HMI - 011', unit='ea', price=None)]).sheet
        sheet['rows'].append({'id': 6, 'cells': []})
        records, blank = extract_catalog_records(sheet)
        self.assertEqual(blank, 1)
        self.assertEqual({key: records[0][key] for key in ('SmartsheetRowID', 'MaterialID', 'Price', 'Active', 'Size', 'Row ID')},
                         {'SmartsheetRowID': '5', 'MaterialID': 'HMI - 011', 'Price': '', 'Active': 'True', 'Size': '', 'Row ID': '5'})


class FakeResponse:
    def __init__(self, status=200, payload=None, chunks=()):
        self.status_code = status
        self._payload = payload or {}
        self._chunks = chunks
        self.text = str(self._payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f'{self.status_code} for url: https://s3.example/file?signature=secret', response=self)

    def iter_content(self, chunk_size):
        return iter(self._chunks)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class SmartsheetClientTest(unittest.TestCase):
    def client(self, responses):
        self.session = FakeSession(responses)
        self.sleeps = []
        return SmartsheetClient('token', self.session, sleep=self.sleeps.append)

    def test_columns_are_paginated_and_counted(self):
        client = self.client([FakeResponse(payload={'data': [{'id': 1}], 'totalPages': 2, 'totalCount': 2}), FakeResponse(payload={'data': [{'id': 2}], 'totalPages': 2, 'totalCount': 2})])
        self.assertEqual([column['id'] for column in client.get_columns('9', page_size=1)], [1, 2])
        self.assertEqual([call[2]['params']['page'] for call in self.session.calls], [1, 2])
        client = self.client([FakeResponse(payload={'data': [{'id': 1}], 'totalPages': 1, 'totalCount': 5})])
        with self.assertRaises(SmartsheetError):
            client.get_columns('9')

    def test_rate_limits_and_server_errors_are_retried_for_reads(self):
        client = self.client([FakeResponse(429), FakeResponse(503), requests.ConnectionError('reset'), FakeResponse(payload={'rows': []})])
        self.assertEqual(client.get_sheet('1'), {'rows': []})
        self.assertEqual(len(self.sleeps), 3)

    def test_column_creation_is_only_retried_on_rate_limit(self):
        client = self.client([FakeResponse(429), FakeResponse(payload={'result': [{'id': 7, 'title': 'T'}]})])
        self.assertEqual(client.create_column('1', 'T', 13)['id'], 7)
        self.assertEqual(self.session.calls[1][2]['json'], [{'title': 'T', 'type': 'TEXT_NUMBER', 'index': 13, 'width': 150}])
        client = self.client([FakeResponse(503)])
        with self.assertRaises(SmartsheetError) as raised:
            client.create_column('1', 'T', 13)
        self.assertTrue(raised.exception.ambiguous)
        self.assertEqual(len(self.session.calls), 1)

    def test_download_errors_do_not_expose_the_url(self):
        client = self.client([FakeResponse(403)])
        with self.assertRaises(SmartsheetError) as raised:
            client.download('https://s3.example/file?signature=secret')
        self.assertNotIn('secret', str(raised.exception))
        self.assertNotIn('s3.example', str(raised.exception))
        client = self.client([FakeResponse(chunks=[b'abc', b'def'])])
        self.assertEqual(client.download('https://s3.example/f'), b'abcdef')
        client = self.client([FakeResponse(chunks=[b'abc', b'def'])])
        with self.assertRaises(SmartsheetError):
            client.download('https://s3.example/f', max_bytes=4)


class RefreshEndpointTest(RefreshTestCase):
    URL = '/api/catalog/refresh'
    KEY = {'X-API-Key': 'power-automate-key'}

    def make_app(self, client, **config):
        return create_app({
            'TESTING': True, 'USERNAME': 'demo', 'PASSWORD': 'test-password', 'SECRET_KEY': 'test-secret', 'BLOB_STORAGE': self.storage,
            'SMARTSHEET_ACCESS_TOKEN': 'token', 'SMARTSHEET_CATALOG_SHEET_ID': '555', 'SMARTSHEET_TRANSACTIONS_SHEET_IDS': f'{{{SHEET_ONE},{SHEET_TWO}}}',
            'CATALOG_REFRESH_API_KEY': 'power-automate-key', 'SMARTSHEET_CLIENT': client, 'RATELIMIT_ENABLED': False, **config,
        }).test_client()

    def test_only_a_valid_api_key_is_accepted_not_website_sessions(self):
        web = self.make_app(FakeSmartsheet([self.existing, sheet_row(2, 'Item A', 'PGE - 002')]))
        self.assertEqual(web.post(self.URL).status_code, 401)
        self.assertEqual(web.post(self.URL, headers={'X-API-Key': 'wrong'}).status_code, 401)
        self.assertEqual(web.post(self.URL, headers={'X-API-Key': ''}).status_code, 401)
        # A signed-in website user cannot trigger it without the key.
        self.assertEqual(web.post('/api/login', json={'username': 'demo', 'password': 'test-password'}).status_code, 200)
        self.assertEqual(web.post(self.URL).status_code, 401)
        self.assertEqual(len(self.catalog_rows()), 1)
        self.assertNotEqual(web.get(self.URL, headers=self.KEY).status_code, 200)
        self.assertEqual(web.post(self.URL, headers=self.KEY).status_code, 200)

    def test_disabled_without_configured_key(self):
        web = self.make_app(FakeSmartsheet([self.existing]), CATALOG_REFRESH_API_KEY='')
        self.assertEqual(web.post(self.URL, headers={'X-API-Key': ''}).status_code, 503)
        self.assertEqual(web.post(self.URL, headers=self.KEY).status_code, 503)

    def test_success_partial_and_failed_statuses(self):
        web = self.make_app(FakeSmartsheet([self.existing, sheet_row(2, 'Item A', 'PGE - 002')]))
        response = web.post(self.URL, headers=self.KEY)
        self.assertEqual((response.status_code, response.json['status'], response.json['summary']['columns_created']), (200, 'success', 1))
        self.assertEqual(web.post(self.URL, headers=self.KEY).json['message'], 'No new catalog items; no changes were required.')

        web = self.make_app(FakeSmartsheet([self.existing, sheet_row(2, 'Item A', 'PGE - 002'), sheet_row(12, 'Item B', 'PGE - 012'), sheet_row(3, 'Item C', 'PGE - 001')]))
        response = web.post(self.URL, headers=self.KEY)
        self.assertEqual((response.status_code, response.json['status'], response.json['summary']['failed_items']), (207, 'partial_success', 1))

        web = self.make_app(FakeSmartsheet([self.existing, sheet_row(4, 'Item D', 'PGE - 001')]))
        response = web.post(self.URL, headers=self.KEY)
        self.assertEqual((response.status_code, response.json['status']), (502, 'failed'))

    def test_second_refresh_is_rejected_while_one_is_running(self):
        web = self.make_app(FakeSmartsheet([self.existing]))
        with self.storage.lock('catalog_refresh.lock'):
            response = web.post(self.URL, headers=self.KEY)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(web.post(self.URL, headers=self.KEY).status_code, 200)

    def test_smartsheet_and_storage_failures(self):
        class Broken(FakeSmartsheet):
            def get_sheet(self, sheet_id):
                raise SmartsheetError('Smartsheet is down')

        web = self.make_app(Broken([]))
        with self.assertLogs(web.application.logger, level='ERROR'):
            response = web.post(self.URL, headers=self.KEY)
        self.assertEqual((response.status_code, response.json['message']), (502, 'Smartsheet is down'))
        self.container.unavailable = True
        with self.assertLogs(web.application.logger, level='ERROR'):
            self.assertEqual(web.post(self.URL, headers=self.KEY).status_code, 503)

    def test_unconfigured_smartsheet_is_reported(self):
        web = self.make_app(FakeSmartsheet([]), SMARTSHEET_CATALOG_SHEET_ID='')
        self.assertEqual(web.post(self.URL, headers=self.KEY).status_code, 503)


if __name__ == '__main__':
    unittest.main()
