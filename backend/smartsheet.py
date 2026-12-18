import csv
import time

import requests

API_URL = 'https://api.smartsheet.com/2.0'

INDEX_SHEET_COLUMNS = {
    'request_number': 8161100209885060,
    'job_name': 3383477449559940,
    'foreman': 7887077076930436,
    'date_needed': 568727682453380,
    'fulfillment': 5072327309823876,
    'delivery_location': 2820527496138628,
    'foreman_notes': 7324127123509124,
    'requested_order_summary': 1694627589296004,
}

TRANSACTION_SHEET_COLUMNS = {
    '1134584038379396': {
        'request': 5487883166977924,
        'request_number': 3236083353292676,
        'submitted': 2686147150778244,
        'status': 7739682980663172,
        'job_name': 2110183446450052,
        'foreman': 6613783073820548,
        'date_needed': 4361983260135300,
        'fulfillment': 8865582887505796,
        'delivery_location': 280596097830788,
        'order_summary': 2532395911516036,
        'foreman_notes': 7035995538886532,
        'shop_note': 5910095632043908,
    },
    '22219402203012': {
        'request': 6522947917090692,
        'request_number': 4271148103405444,
        'submitted': 8774747730775940,
        'status': 189760941100932,
        'job_name': 4693360568471428,
        'foreman': 2441560754786180,
        'date_needed': 6945160382156676,
        'fulfillment': 1315660847943556,
        'delivery_location': 5819260475314052,
        'order_summary': 3567460661628804,
        'foreman_notes': 8071060288999300,
        'shop_note': 752710894522244,
    },
}

# Column IDs of the transactions sheet (see smartsheet_columns.csv).
JOB_NAME_COLUMN = 2110183446450052
FOREMAN_COLUMN = 6613783073820548
DATE_NEEDED_COLUMN = 4361983260135300
FULFILLMENT_COLUMN = 8865582887505796
DELIVERY_COLUMN = 280596097830788
FOREMAN_NOTES_COLUMN = 7035995538886532


class SmartsheetError(Exception):
    def __init__(self, message, ambiguous=False):
        super().__init__(message)
        self.ambiguous = ambiguous


def parse_transaction_sheet_ids(value):
    if isinstance(value, (list, tuple, set)):
        raw_ids = value
    else:
        raw_ids = str(value or '').strip().strip('{}[]()').split(',')
    sheet_ids = [str(sheet_id).strip() for sheet_id in raw_ids if str(sheet_id).strip()]
    if not sheet_ids or any(not sheet_id.isdigit() or int(sheet_id) <= 0 for sheet_id in sheet_ids):
        raise SmartsheetError('Configure SMARTSHEET_TRANSACTIONS_SHEET_IDS as a comma-separated list of valid sheet IDs.')
    sheet_ids = [str(int(sheet_id)) for sheet_id in sheet_ids]
    if len(sheet_ids) != len(set(sheet_ids)):
        raise SmartsheetError('SMARTSHEET_TRANSACTIONS_SHEET_IDS contains duplicate sheet IDs.')
    return sheet_ids


def load_material_mapping(source):
    """Parse the material mapping from an open text stream; the stream is closed afterwards."""
    required = {'sheetid_ss', 'columnid_ss', 'column_name_ss', 'materialid'}
    material_destinations = {}
    occupied_columns = {}
    with source:
        reader = csv.DictReader(source)
        headers = {header.strip().casefold() for header in (reader.fieldnames or [])}
        if not required.issubset(headers):
            raise SmartsheetError('The material mapping CSV must contain SheetID_SS, ColumnID_SS, Column_name_SS, and MaterialID columns.')
        for row_number, row in enumerate(reader, start=2):
            values = {key.strip().casefold(): (value or '').strip() for key, value in row.items() if key}
            sheet_id = values.get('sheetid_ss', '')
            column_id = values.get('columnid_ss', '')
            material_id = values.get('materialid', '')
            column_name = values.get('column_name_ss', '')
            if not all((sheet_id, column_id, material_id, column_name)) or not sheet_id.isdigit() or not column_id.isdigit() or int(sheet_id) <= 0 or int(column_id) <= 0:
                raise SmartsheetError(f'Material mapping row {row_number} has missing or invalid IDs/values.')
            sheet_id = str(int(sheet_id))
            column_id = str(int(column_id))
            sheet_columns = TRANSACTION_SHEET_COLUMNS.get(sheet_id)
            if not sheet_columns:
                raise SmartsheetError(f'Transaction sheet {sheet_id} has no configured common-column mapping.')
            if int(column_id) in sheet_columns.values():
                raise SmartsheetError(f'Material mapping row {row_number} conflicts with a common column on sheet {sheet_id}.')
            destination = (sheet_id, column_id)
            previous = material_destinations.get(material_id)
            if previous is not None and previous != destination:
                raise SmartsheetError(f'MaterialID {material_id} has ambiguous mappings to multiple transaction columns.')
            occupied_key = (sheet_id, column_id)
            previous_material = occupied_columns.get(occupied_key)
            if previous_material is not None and previous_material != material_id:
                raise SmartsheetError(f'Material column {column_id} on sheet {sheet_id} is mapped to multiple MaterialIDs.')
            material_destinations[material_id] = destination
            occupied_columns[occupied_key] = material_id
    return material_destinations


def group_materials_by_sheet(quantities, material_mapping, configured_sheet_ids):
    configured = set(configured_sheet_ids)
    grouped = {sheet_id: {} for sheet_id in configured_sheet_ids}
    for material_id, quantity in quantities.items():
        if type(quantity) is not int or quantity <= 0:
            raise SmartsheetError(f'MaterialID {material_id} has an invalid requested quantity.')
        destination = material_mapping.get(material_id)
        if destination is None:
            raise SmartsheetError(f'MaterialID {material_id} has no transaction-sheet mapping.')
        sheet_id, column_id = destination
        if sheet_id not in configured:
            raise SmartsheetError(f'MaterialID {material_id} maps to unconfigured transaction sheet {sheet_id}.')
        grouped[sheet_id][column_id] = quantity
    return {sheet_id: columns for sheet_id, columns in grouped.items() if columns}


def build_transaction_sheet_payload(sheet_id, order, material_columns, request_number):
    columns = TRANSACTION_SHEET_COLUMNS.get(sheet_id)
    if not columns:
        raise SmartsheetError(f'Transaction sheet {sheet_id} has no configured column mapping.')
    values = {
        'job_name': order['project'],
        'foreman': order['foreman'],
        'date_needed': order['neededBy'],
        'fulfillment': order['fulfillment'],
        'delivery_location': order['address'],
        'foreman_notes': order['notes'],
    }
    cells = [{'columnId': columns[key], 'value': value, 'strict': False} for key, value in values.items() if value]
    cells.append({'columnId': columns['request_number'], 'value': request_number, 'strict': False})
    cells.extend({'columnId': int(column_id), 'value': quantity, 'strict': False} for column_id, quantity in material_columns.items())
    return {'toBottom': True, 'cells': cells}


def generate_requested_order_summary(items):
    return '\n'.join(f'{quantity} X {name}' for name, quantity in items if name and type(quantity) is int and quantity > 0)


def build_index_sheet_payload(order, requested_order_summary):
    values = {
        'job_name': order['project'],
        'foreman': order['foreman'],
        'date_needed': order['neededBy'],
        'fulfillment': order['fulfillment'],
        'delivery_location': order['address'],
        'foreman_notes': order['notes'],
        'requested_order_summary': requested_order_summary,
    }
    cells = [
        {'columnId': INDEX_SHEET_COLUMNS[key], 'value': value, 'strict': False}
        for key, value in values.items()
        if value
    ]
    return {'toBottom': True, 'cells': cells}


def submit_smartsheet_row(token, sheet_id, row):
    try:
        response = requests.post(
            f'{API_URL}/sheets/{sheet_id}/rows',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json=[row],
            timeout=30,
        )
        response.raise_for_status()
        result = response.json().get('result', [])
        if isinstance(result, dict):
            result = [result]
        if not result or not isinstance(result[0], dict) or result[0].get('id') is None:
            raise SmartsheetError('Smartsheet accepted the request but did not return the created row ID.', ambiguous=True)
        return str(result[0]['id'])
    except requests.RequestException as error:
        detail = error.response.text if getattr(error, 'response', None) is not None else str(error)
        ambiguous = error.response is None or error.response.status_code >= 500
        raise SmartsheetError(detail, ambiguous=ambiguous) from error


def get_index_request_number(token, sheet_id, row_id):
    try:
        response = requests.get(
            f'{API_URL}/sheets/{sheet_id}/rows/{row_id}',
            headers={'Authorization': f'Bearer {token}'},
            timeout=30,
        )
        response.raise_for_status()
        row = response.json()
    except requests.RequestException as error:
        detail = error.response.text if getattr(error, 'response', None) is not None else str(error)
        raise SmartsheetError(detail) from error

    for cell in row.get('cells', []):
        if cell.get('columnId') == INDEX_SHEET_COLUMNS['request_number']:
            value = cell.get('displayValue') or cell.get('value')
            if value is not None and str(value).strip():
                return str(value).strip()
            break
    raise SmartsheetError(f'Index Sheet row {row_id} does not yet contain a generated Request #.')


def attach_pdf_to_row(token, sheet_id, row_id, filename, pdf_bytes):
    try:
        response = requests.post(
            f'{API_URL}/sheets/{sheet_id}/rows/{row_id}/attachments',
            headers={'Authorization': f'Bearer {token}'},
            files={'file': (filename, pdf_bytes, 'application/pdf')},
            timeout=60,
        )
        response.raise_for_status()
        attachment = response.json().get('result', {})
        if not isinstance(attachment, dict) or attachment.get('id') is None:
            raise SmartsheetError('Smartsheet accepted the PDF but did not return its attachment ID.', ambiguous=True)
        return str(attachment['id'])
    except requests.RequestException as error:
        detail = error.response.text if getattr(error, 'response', None) is not None else str(error)
        ambiguous = error.response is None or error.response.status_code >= 500
        raise SmartsheetError(detail, ambiguous=ambiguous) from error


def submit_order_to_index_sheet(token, sheet_id, row):
    return submit_smartsheet_row(token, sheet_id, row)


def load_material_columns(source):
    """Return {MaterialID: Smartsheet ColumnID} from the permanent mapping CSV text stream."""
    with source:
        return {row['MaterialID'].strip(): int(row['ColumnID_SS']) for row in csv.DictReader(source) if row.get('MaterialID') and row.get('ColumnID_SS')}


def build_row(order, quantities, material_columns, names):
    """Build one Smartsheet row: header fields plus one quantity cell per material column."""
    unmapped = [material_id for material_id in quantities if material_id not in material_columns]
    if unmapped:
        raise SmartsheetError(f'No Smartsheet column for: {", ".join(sorted(unmapped))}')
    cells = [
        {'columnId': JOB_NAME_COLUMN, 'value': order['project']},
        {'columnId': FOREMAN_COLUMN, 'value': order['foreman']},
        {'columnId': DATE_NEEDED_COLUMN, 'value': order['neededBy']},
        {'columnId': FULFILLMENT_COLUMN, 'value': order['fulfillment']},
    ]
    if order['address']:
        cells.append({'columnId': DELIVERY_COLUMN, 'value': order['address']})
    if order['notes']:
        cells.append({'columnId': FOREMAN_NOTES_COLUMN, 'value': order['notes']})
    cells += [{'columnId': material_columns[material_id], 'value': quantity} for material_id, quantity in quantities.items()]
    return {'toBottom': True, 'cells': [{**cell, 'strict': False} for cell in cells]}


def insert_row(token, sheet_id, row):
    try:
        response = requests.post(
            f'{API_URL}/sheets/{sheet_id}/rows',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json=[row],
            timeout=30,
        )
        response.raise_for_status()
    except requests.RequestException as error:
        detail = error.response.text if getattr(error, 'response', None) is not None else str(error)
        raise SmartsheetError(detail) from error


class SmartsheetClient:
    """Smartsheet API calls used by the catalog refresh, with retries for rate limits and temporary failures."""

    RETRYABLE_STATUS_CODES = {500, 502, 503, 504}

    def __init__(self, token, session=None, max_attempts=5, sleep=time.sleep):
        self._headers = {'Authorization': f'Bearer {token}'}
        self._session = session or requests.Session()
        self._max_attempts = max_attempts
        self._sleep = sleep

    def _send(self, method, url, *, safe_to_retry, headers=None, timeout=90, stream=False, **kwargs):
        """Send a request, retrying rate limits (and, for repeatable requests, temporary failures) with backoff."""
        for attempt in range(1, self._max_attempts + 1):
            last_attempt = attempt == self._max_attempts
            try:
                response = self._session.request(method, url, headers=headers, timeout=timeout, stream=stream, **kwargs)
            except requests.RequestException:
                if not safe_to_retry or last_attempt:
                    raise
                self._sleep(min(30, 2 ** attempt))
                continue
            if not last_attempt and (response.status_code == 429 or (safe_to_retry and response.status_code in self.RETRYABLE_STATUS_CODES)):
                response.close()
                self._sleep(min(30, 2 ** attempt))
                continue
            return response

    def _json(self, method, path, *, safe_to_retry, **kwargs):
        try:
            response = self._send(method, f'{API_URL}{path}', safe_to_retry=safe_to_retry, headers=self._headers, **kwargs)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as error:
            detail = error.response.text if getattr(error, 'response', None) is not None else str(error)
            ambiguous = not safe_to_retry and (getattr(error, 'response', None) is None or error.response.status_code >= 500)
            raise SmartsheetError(detail, ambiguous=ambiguous) from error

    def get_sheet(self, sheet_id):
        return self._json('GET', f'/sheets/{sheet_id}', safe_to_retry=True, params={'includeAll': 'true'})

    
    def get_sheet_rows(self, sheet_id, column_ids, page_size=500):
        """Retrieve all rows for selected columns with pagination."""
        rows = []
        seen_row_ids = set()
        page = 1
        expected_total = None

        while True:
            data = self._json(
                'GET',
                f'/sheets/{sheet_id}',
                safe_to_retry=True,
                params={
                    'columnIds': ','.join(map(str, column_ids)),
                    'pageSize': page_size,
                    'page': page,
                },
            )

            page_rows = data.get('rows')
            total = data.get('totalRowCount')

            if not isinstance(page_rows, list) or type(total) is not int:
                raise SmartsheetError(
                    f'Sheet {sheet_id}: invalid row response.'
                )

            if expected_total is None:
                expected_total = total

            if total != expected_total:
                raise SmartsheetError(
                    f'Sheet {sheet_id}: row count changed during refresh. '
                    'Please retry.'
                )

            for row in page_rows:
                row_id = row.get('id')

                if row_id is None or row_id in seen_row_ids:
                    raise SmartsheetError(
                        f'Sheet {sheet_id}: missing or duplicate row ID.'
                    )

                seen_row_ids.add(row_id)
                rows.append(row)

            if len(rows) == expected_total:
                return rows

            if not page_rows or len(rows) > expected_total:
                raise SmartsheetError(
                    f'Sheet {sheet_id}: expected {expected_total} rows '
                    f'but retrieved {len(rows)}.'
                )

            page += 1

    def get_columns(self, sheet_id, page_size=100):
        columns = []
        page = 1
        while True:
            data = self._json('GET', f'/sheets/{sheet_id}/columns', safe_to_retry=True, params={'pageSize': page_size, 'page': page})
            columns.extend(data.get('data', []))
            if page >= data.get('totalPages', 1):
                break
            page += 1
        total = data.get('totalCount')
        if total is not None and len(columns) != total:
            raise SmartsheetError(f'Sheet {sheet_id}: expected {total} columns but retrieved {len(columns)}.')
        return columns

    def create_column(self, sheet_id, title, index, width=150):
        payload = [{'title': title, 'type': 'TEXT_NUMBER', 'index': index, 'width': width}]
        result = self._json('POST', f'/sheets/{sheet_id}/columns', safe_to_retry=False, json=payload).get('result', [])
        if isinstance(result, dict):
            result = [result]
        if len(result) != 1 or result[0].get('id') is None:
            raise SmartsheetError('Smartsheet accepted the column request but did not return the new column ID.', ambiguous=True)
        return result[0]

    def get_row_attachments(self, sheet_id, row_id):
        return self._json('GET', f'/sheets/{sheet_id}/rows/{row_id}/attachments', safe_to_retry=True, params={'includeAll': 'true'}).get('data', [])

    def get_attachment(self, sheet_id, attachment_id):
        return self._json('GET', f'/sheets/{sheet_id}/attachments/{attachment_id}', safe_to_retry=True)

    def download(self, url, max_bytes=25 * 1024 * 1024):
        """Download a temporary attachment URL into memory. Errors never include the URL, which grants access to the file."""
        try:
            response = self._send('GET', url, safe_to_retry=True, timeout=120, stream=True)
            with response:
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    content.extend(chunk)
                    if len(content) > max_bytes:
                        raise SmartsheetError(f'The attachment is larger than {max_bytes // (1024 * 1024)} MB.')
                return bytes(content)
        except requests.RequestException as error:
            status = getattr(getattr(error, 'response', None), 'status_code', None)
            raise SmartsheetError(f'The attachment download failed ({status or type(error).__name__}).') from None
