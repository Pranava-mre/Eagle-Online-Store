import unittest
from unittest.mock import Mock, patch

from backend.app import create_app
from backend.blob_storage import CATALOG_BLOB_NAME, MATERIAL_MAPPING_BLOB_NAME
from backend.blob_test_support import make_storage
from backend.smartsheet import (
    INDEX_SHEET_COLUMNS,
    SmartsheetError,
    TRANSACTION_SHEET_COLUMNS,
    attach_pdf_to_row,
    build_index_sheet_payload,
    generate_requested_order_summary,
    get_index_request_number,
    submit_order_to_index_sheet,
)
from backend.order_pdf import create_order_pdf

SHEET_ONE = '1134584038379396'
SHEET_TWO = '22219402203012'
SUBMISSION_ID = '12345678-1234-5678-1234-567812345678'


class IndexSheetSubmissionTest(unittest.TestCase):
    def setUp(self):
        self.storage, self.container = make_storage()
        self.storage.write_text(
            CATALOG_BLOB_NAME,
            'Item,Category,Unit,Size,Price,Active,MaterialID\n'
            'Gloves,PPE,pack,,1.00,TRUE,MAT1\n'
            'Safety Vest,PPE,ea,,2.00,TRUE,MAT2\n'
            'Dust Mask,PPE,box,,3.00,TRUE,MAT3\n',
        )
        self.mapping_text = (
            'SheetID_SS,ColumnID_SS,Column_name_SS,MaterialID\n'
            f'{SHEET_ONE},900001,Gloves (pack),MAT1\n'
            f'{SHEET_TWO},900002,Safety Vest (ea),MAT2\n'
            f'{SHEET_ONE},900003,Dust Mask (box),MAT3\n'
        )
        self.storage.write_text(MATERIAL_MAPPING_BLOB_NAME, self.mapping_text)
        self.app = create_app({
            'TESTING': True,
            'USERNAME': 'demo',
            'PASSWORD': 'test-password',
            'SECRET_KEY': 'test-secret',
            'BLOB_STORAGE': self.storage,
            'SMARTSHEET_ACCESS_TOKEN': 'test-token',
            'SMARTSHEET_TRANSACTION_INDEX_SHEET_ID': '3333333333333333',
            'SMARTSHEET_TRANSACTIONS_SHEET_IDS': f'{{{SHEET_ONE},{SHEET_TWO}}}',
            'RATELIMIT_ENABLED': False,
        })
        self.client = self.app.test_client()
        self.client.post('/api/login', json={'username': 'demo', 'password': 'test-password'})
        self.products = self.client.get('/api/catalog').json['products']
        request_number_patcher = patch('backend.app.get_index_request_number', return_value='ESR-0042')
        request_number_patcher.start()
        self.addCleanup(request_number_patcher.stop)
        attachment_patcher = patch('backend.app.attach_pdf_to_row', return_value='attachment-123')
        attachment_patcher.start()
        self.addCleanup(attachment_patcher.stop)

    def add_to_cart(self, product, quantity):
        for _ in range(quantity):
            response = self.client.post(
                '/api/cart',
                json={'productId': product['id'], 'delta': 1},
                headers={'X-Cart-User': 'legacy-account'},
            )
            self.assertEqual(response.status_code, 200)

    def submit_order(self):
        return self.client.post('/api/orders', headers={
            'X-Cart-User': 'legacy-account',
            'Idempotency-Key': SUBMISSION_ID,
        }, json={
            'project': 'Example Job',
            'foreman': 'Alex Example',
            'neededBy': '2026-12-15',
            'fulfillment': 'Delivery',
            'address': 'Main entrance',
            'notes': 'Call on arrival',
        })

    def test_summary_preserves_order_and_omits_empty_quantities(self):
        summary = generate_requested_order_summary([
            ('Gloves (pack)', 5),
            ('No quantity', 0),
            ('Safety Vest (ea)', 10),
        ])
        self.assertEqual(summary, '5 X Gloves (pack)\n10 X Safety Vest (ea)')

    def test_order_pdf_is_a_valid_pdf_with_order_content(self):
        pdf = create_order_pdf(
            {'project': 'Example Job', 'foreman': 'Alex Example', 'neededBy': '2026-12-15', 'fulfillment': 'Delivery', 'address': 'Main entrance', 'notes': 'Call on arrival'},
            [{'name': 'PPE', 'items': [{'name': 'Gloves', 'quantity': 5, 'unit': 'pair', 'size': ''}]}],
        )
        self.assertTrue(pdf.startswith(b'%PDF-'))
        self.assertLess(len(pdf), 30 * 1024 * 1024)

    def test_index_payload_contains_only_phase_one_columns(self):
        order = {
            'project': 'Example Job',
            'foreman': 'Alex Example',
            'neededBy': '2026-12-15',
            'fulfillment': 'Delivery',
            'address': 'Main entrance',
            'notes': 'Call on arrival',
        }
        payload = build_index_sheet_payload(order, '5 X Gloves (pack)')
        self.assertEqual(payload['toBottom'], True)
        self.assertEqual({cell['columnId'] for cell in payload['cells']}, set(INDEX_SHEET_COLUMNS.values()) - {INDEX_SHEET_COLUMNS['request_number']})
        self.assertEqual(next(cell['value'] for cell in payload['cells'] if cell['columnId'] == INDEX_SHEET_COLUMNS['requested_order_summary']), '5 X Gloves (pack)')

    def test_request_number_get_reads_display_value_from_new_index_row(self):
        response = Mock()
        response.json.return_value = {'id': 'index-row', 'cells': [
            {'columnId': INDEX_SHEET_COLUMNS['request_number'], 'value': 42, 'displayValue': 'ESR-0042'},
        ]}
        with patch('backend.smartsheet.requests.get', return_value=response) as get:
            request_number = get_index_request_number('token', 'index-sheet', 'index-row')
        self.assertEqual(request_number, 'ESR-0042')
        get.assert_called_once_with(
            'https://api.smartsheet.com/2.0/sheets/index-sheet/rows/index-row',
            headers={'Authorization': 'Bearer token'},
            timeout=30,
        )

    def test_api_helper_posts_one_row_and_returns_row_id(self):
        response = Mock()
        response.json.return_value = {'result': [{'id': 123456789}]}
        row = {'toBottom': True, 'cells': []}
        with patch('backend.smartsheet.requests.post', return_value=response) as post:
            row_id = submit_order_to_index_sheet('test-token', 'index-sheet-id', row)

        self.assertEqual(row_id, '123456789')
        post.assert_called_once_with(
            'https://api.smartsheet.com/2.0/sheets/index-sheet-id/rows',
            headers={'Authorization': 'Bearer test-token', 'Content-Type': 'application/json'},
            json=[row],
            timeout=30,
        )

    def test_pdf_attachment_helper_uses_multipart_and_returns_attachment_id(self):
        response = Mock()
        response.json.return_value = {'result': {'id': 7654321}}
        pdf = b'%PDF-mock'
        with patch('backend.smartsheet.requests.post', return_value=response) as post:
            attachment_id = attach_pdf_to_row('token', 'index-sheet', 'row-123', 'request.pdf', pdf)
        self.assertEqual(attachment_id, '7654321')
        post.assert_called_once_with(
            'https://api.smartsheet.com/2.0/sheets/index-sheet/rows/row-123/attachments',
            headers={'Authorization': 'Bearer token'},
            files={'file': ('request.pdf', pdf, 'application/pdf')},
            timeout=60,
        )

    def test_submit_routes_both_sheets_and_returns_created_row_ids(self):
        self.add_to_cart(self.products[0], 5)
        self.add_to_cart(self.products[1], 10)
        with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', 'sheet-one-row', 'sheet-two-row']) as submit:
            response = self.submit_order()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['submitted'], True)
        self.assertEqual(response.json['index_sheet']['row_id'], 'index-row')
        self.assertEqual(response.json['index_sheet']['request_number'], 'ESR-0042')
        self.assertEqual(response.json['index_attachment'], {
            'sheet_id': '3333333333333333',
            'row_id': 'index-row',
            'attachment_id': 'attachment-123',
            'filename': f'equipment-request-{SUBMISSION_ID}.pdf',
            'status': 'succeeded',
        })
        self.assertEqual(response.json['transaction_sheets'], [
            {'sheet_id': SHEET_ONE, 'row_id': 'sheet-one-row', 'material_count': 1, 'status': 'succeeded'},
            {'sheet_id': SHEET_TWO, 'row_id': 'sheet-two-row', 'material_count': 1, 'status': 'succeeded'},
        ])
        self.assertEqual(response.json['cartCleared'], True)
        self.assertEqual(submit.call_count, 3)
        token, sheet_id, row = submit.call_args_list[0].args
        self.assertEqual((token, sheet_id), ('test-token', '3333333333333333'))
        self.assertEqual(row['toBottom'], True)
        values = {cell['columnId']: cell['value'] for cell in row['cells']}
        self.assertEqual(values[INDEX_SHEET_COLUMNS['job_name']], 'Example Job')
        self.assertEqual(values[INDEX_SHEET_COLUMNS['foreman']], 'Alex Example')
        self.assertEqual(values[INDEX_SHEET_COLUMNS['date_needed']], '2026-12-15')
        self.assertEqual(values[INDEX_SHEET_COLUMNS['fulfillment']], 'Delivery')
        self.assertEqual(values[INDEX_SHEET_COLUMNS['delivery_location']], 'Main entrance')
        self.assertEqual(values[INDEX_SHEET_COLUMNS['foreman_notes']], 'Call on arrival')
        self.assertEqual(values[INDEX_SHEET_COLUMNS['requested_order_summary']], '5 X Gloves (pack)\n10 X Safety Vest (ea)')
        self.assertEqual(submit.call_args_list[1].args[1], SHEET_ONE)
        sheet_one_values = {cell['columnId']: cell['value'] for cell in submit.call_args_list[1].args[2]['cells']}
        self.assertEqual(sheet_one_values[TRANSACTION_SHEET_COLUMNS[SHEET_ONE]['job_name']], 'Example Job')
        self.assertEqual(sheet_one_values[TRANSACTION_SHEET_COLUMNS[SHEET_ONE]['foreman']], 'Alex Example')
        self.assertEqual(sheet_one_values[TRANSACTION_SHEET_COLUMNS[SHEET_ONE]['date_needed']], '2026-12-15')
        self.assertEqual(sheet_one_values[TRANSACTION_SHEET_COLUMNS[SHEET_ONE]['fulfillment']], 'Delivery')
        self.assertEqual(sheet_one_values[TRANSACTION_SHEET_COLUMNS[SHEET_ONE]['delivery_location']], 'Main entrance')
        self.assertEqual(sheet_one_values[TRANSACTION_SHEET_COLUMNS[SHEET_ONE]['foreman_notes']], 'Call on arrival')
        self.assertEqual(sheet_one_values[TRANSACTION_SHEET_COLUMNS[SHEET_ONE]['request_number']], 'ESR-0042')
        self.assertEqual(sheet_one_values[900001], 5)
        self.assertNotIn(900002, sheet_one_values)
        self.assertNotIn(TRANSACTION_SHEET_COLUMNS[SHEET_ONE]['order_summary'], sheet_one_values)
        self.assertEqual(submit.call_args_list[2].args[1], SHEET_TWO)
        sheet_two_values = {cell['columnId']: cell['value'] for cell in submit.call_args_list[2].args[2]['cells']}
        self.assertEqual(sheet_two_values[TRANSACTION_SHEET_COLUMNS[SHEET_TWO]['job_name']], 'Example Job')
        self.assertEqual(sheet_two_values[TRANSACTION_SHEET_COLUMNS[SHEET_TWO]['foreman']], 'Alex Example')
        self.assertEqual(sheet_two_values[TRANSACTION_SHEET_COLUMNS[SHEET_TWO]['date_needed']], '2026-12-15')
        self.assertEqual(sheet_two_values[TRANSACTION_SHEET_COLUMNS[SHEET_TWO]['fulfillment']], 'Delivery')
        self.assertEqual(sheet_two_values[TRANSACTION_SHEET_COLUMNS[SHEET_TWO]['delivery_location']], 'Main entrance')
        self.assertEqual(sheet_two_values[TRANSACTION_SHEET_COLUMNS[SHEET_TWO]['foreman_notes']], 'Call on arrival')
        self.assertEqual(sheet_two_values[TRANSACTION_SHEET_COLUMNS[SHEET_TWO]['request_number']], 'ESR-0042')
        self.assertEqual(sheet_two_values[900002], 10)
        self.assertNotIn(900001, sheet_two_values)
        self.assertNotIn(TRANSACTION_SHEET_COLUMNS[SHEET_TWO]['order_summary'], sheet_two_values)
        self.assertEqual(self.client.get('/api/cart').json['cart'], {})

    def test_pdf_is_attached_to_index_row_only(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.attach_pdf_to_row', return_value='attachment-456') as attach:
            with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', 'transaction-row']):
                response = self.submit_order()
        self.assertEqual(response.status_code, 200)
        attach.assert_called_once()
        token, sheet_id, row_id, filename, pdf = attach.call_args.args
        self.assertEqual((token, sheet_id, row_id), ('test-token', '3333333333333333', 'index-row'))
        self.assertTrue(filename.endswith('.pdf'))
        self.assertTrue(pdf.startswith(b'%PDF-'))

    def test_single_sheet_one_receives_one_row(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', 'transaction-row']) as submit:
            response = self.submit_order()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(response.json['transaction_sheets'][0]['sheet_id'], SHEET_ONE)

    def test_single_sheet_two_receives_one_row(self):
        self.add_to_cart(self.products[1], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', 'transaction-row']) as submit:
            response = self.submit_order()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(response.json['transaction_sheets'][0]['sheet_id'], SHEET_TWO)

    def test_unmapped_material_is_rejected_before_any_write(self):
        self.storage.write_text(
            MATERIAL_MAPPING_BLOB_NAME,
            f'SheetID_SS,ColumnID_SS,Column_name_SS,MaterialID\n{SHEET_TWO},900002,Safety Vest (ea),MAT2\n',
        )
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row') as submit:
            response = self.submit_order()
        self.assertEqual(response.status_code, 400)
        self.assertIn('MAT1', response.json['error'])
        submit.assert_not_called()
        self.assertTrue(self.client.get('/api/cart').json['cart'])

    def test_unavailable_mapping_blob_is_rejected_before_any_write(self):
        self.storage.delete(MATERIAL_MAPPING_BLOB_NAME)
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row') as submit:
            with self.assertLogs(self.app.logger, level='ERROR'):
                response = self.submit_order()
        self.assertEqual(response.status_code, 503)
        self.assertIn('material mapping', response.json['error'])
        submit.assert_not_called()
        self.assertTrue(self.client.get('/api/cart').json['cart'])

    def test_ambiguous_mapping_is_rejected_before_any_write(self):
        self.storage.write_text(MATERIAL_MAPPING_BLOB_NAME, self.mapping_text + f'{SHEET_TWO},900004,Gloves (pack),MAT1\n')
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row') as submit:
            response = self.submit_order()
        self.assertEqual(response.status_code, 400)
        self.assertIn('ambiguous', response.json['error'])
        submit.assert_not_called()

    def test_conflicting_material_column_is_rejected_before_any_write(self):
        self.storage.write_text(MATERIAL_MAPPING_BLOB_NAME, self.mapping_text + f'{SHEET_ONE},900001,Conflicting material,MAT4\n')
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row') as submit:
            response = self.submit_order()
        self.assertEqual(response.status_code, 400)
        self.assertIn('mapped to multiple MaterialIDs', response.json['error'])
        submit.assert_not_called()

    def test_index_failure_preserves_cart_and_does_not_create_transaction_rows(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=SmartsheetError('API failure')) as submit:
            with self.assertLogs(self.app.logger, level='ERROR'):
                response = self.submit_order()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(submit.call_count, 1)
        self.assertEqual(self.client.get('/api/cart').json['cart'], {self.products[0]['id']: 1})

    def test_request_number_lookup_retry_does_not_recreate_index_row(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', 'transaction-row']) as submit:
            with patch('backend.app.get_index_request_number', side_effect=[SmartsheetError('not ready'), 'ESR-0042']):
                first = self.submit_order()
                self.assertEqual(first.status_code, 502)
                self.assertTrue(first.json['retryable'])
                second = self.submit_order()
        self.assertEqual(second.status_code, 200)
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(submit.call_args_list[0].args[1], '3333333333333333')
        self.assertEqual(submit.call_args_list[1].args[1], SHEET_ONE)
        tx_values = {cell['columnId']: cell['value'] for cell in submit.call_args_list[1].args[2]['cells']}
        self.assertEqual(tx_values[TRANSACTION_SHEET_COLUMNS[SHEET_ONE]['request_number']], 'ESR-0042')

    def test_transaction_failure_retries_only_failed_operation(self):
        self.add_to_cart(self.products[0], 1)
        self.add_to_cart(self.products[1], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=[
            'index-row', 'sheet-one-row', SmartsheetError('rejected'),
        ]) as submit:
            response = self.submit_order()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json['partialResult']['index_sheet']['row_id'], 'index-row')
        self.assertEqual(response.json['partialResult']['transaction_sheets'][0]['row_id'], 'sheet-one-row')
        self.assertEqual(self.client.get('/api/cart').json, {'cart': {self.products[0]['id']: 1, self.products[1]['id']: 1}, 'userId': 'legacy-account'})
        self.assertEqual(submit.call_count, 3)

        self.storage.write_text(MATERIAL_MAPPING_BLOB_NAME, 'invalid mapping changed after initial validation')
        with patch('backend.app.submit_smartsheet_row', return_value='sheet-two-row') as retry:
            response = self.submit_order()
        self.assertEqual(response.status_code, 200)
        retry.assert_called_once()
        self.assertEqual(retry.call_args.args[1], SHEET_TWO)
        self.assertEqual(response.json['index_sheet']['row_id'], 'index-row')
        self.assertEqual(self.client.get('/api/cart').json['cart'], {})

    def test_definite_attachment_failure_retries_attachment_without_recreating_index(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', 'transaction-row']) as submit:
            with patch('backend.app.attach_pdf_to_row', side_effect=[SmartsheetError('rejected'), 'attachment-123']) as attach:
                first = self.submit_order()
                self.assertEqual(first.status_code, 502)
                self.assertEqual(first.json['partialResult']['index_sheet']['row_id'], 'index-row')
                second = self.submit_order()
        self.assertEqual(second.status_code, 200)
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(attach.call_count, 2)
        self.assertEqual(attach.call_args_list[1].args[1:3], ('3333333333333333', 'index-row'))

    def test_ambiguous_attachment_failure_blocks_retry_to_prevent_duplicate_file(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row', return_value='index-row') as submit:
            with patch('backend.app.attach_pdf_to_row', side_effect=SmartsheetError('upload timeout', ambiguous=True)) as attach:
                first = self.submit_order()
                self.assertEqual(first.status_code, 409)
                self.assertFalse(first.json['retryable'])
                second = self.submit_order()
        self.assertEqual(second.status_code, 409)
        self.assertEqual(submit.call_count, 1)
        self.assertEqual(attach.call_count, 1)

    def test_ambiguous_write_blocks_blind_replay(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', SmartsheetError('timeout', ambiguous=True)]) as submit:
            response = self.submit_order()
        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.json['retryable'])
        with patch('backend.app.submit_smartsheet_row') as retry:
            response = self.submit_order()
        self.assertEqual(response.status_code, 409)
        retry.assert_not_called()
        self.assertEqual(submit.call_count, 2)

    def test_repeated_completed_submission_does_not_create_duplicate_rows(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', 'transaction-row']) as submit:
            first = self.submit_order()
            second = self.submit_order()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json['index_sheet']['row_id'], 'index-row')
        self.assertEqual(submit.call_count, 2)

    def test_submission_key_cannot_be_reused_for_an_edited_order(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', 'transaction-row']):
            self.assertEqual(self.submit_order().status_code, 200)
        changed = self.client.post('/api/orders', headers={
            'X-Cart-User': 'legacy-account', 'Idempotency-Key': SUBMISSION_ID,
        }, json={
            'project': 'Different Job', 'foreman': 'Alex Example', 'neededBy': '2026-12-15',
            'fulfillment': 'Delivery', 'address': 'Main entrance', 'notes': 'Call on arrival',
        })
        self.assertEqual(changed.status_code, 409)

    def test_cart_cleanup_failure_does_not_hide_created_row_ids(self):
        self.add_to_cart(self.products[0], 1)
        with patch('backend.app.submit_smartsheet_row', side_effect=['index-row', 'transaction-row']) as submit:
            with patch('backend.app.CartStore.clear', side_effect=OSError('disk error')):
                with self.assertLogs(self.app.logger, level='ERROR'):
                    response = self.submit_order()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['index_sheet']['row_id'], 'index-row')
        self.assertEqual(response.json['transaction_sheets'][0]['row_id'], 'transaction-row')
        self.assertFalse(response.json['cartCleared'])
        retry = self.submit_order()
        self.assertEqual(retry.status_code, 200)
        self.assertTrue(retry.json['cartCleared'])
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(self.client.get('/api/cart').json['cart'], {})


if __name__ == '__main__':
    unittest.main()