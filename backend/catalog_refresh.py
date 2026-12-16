"""Synchronizes new rows of the Smartsheet catalog sheet with the transaction sheet, mapping CSV, images and catalog CSV.

A catalog row is "new" while its SmartsheetRowID is missing from the catalog CSV in blob storage. The CSV row is written
last, so any item that fails part-way is picked up again by the next run, which reuses the column, mapping entry and
images already created for it.
"""
import codecs
import csv
import io
import logging
import mimetypes
import re
from collections import Counter
from pathlib import Path

from backend.blob_storage import BlobConflictError, BlobNotFoundError, BlobStorageError
from backend.smartsheet import SmartsheetError, TRANSACTION_SHEET_COLUMNS

logger = logging.getLogger(__name__)

MAX_SHEET_COLUMNS = 400
INSERT_INDEX = 13
ATTACHMENT_ID_METADATA = 'smartsheet_attachment_id'
MAX_REPORTED_DIFFERENCES = 25

# Catalog CSV column -> title of the Smartsheet catalog sheet column it is read from.
CATALOG_SHEET_TITLES = {
    'Item': 'Item',
    'Category': 'Category',
    'Category Codes': 'Category Codes',
    'Category Codes Numbered Helper': 'Category Codes Numbered Helper',
    'MaterialID': 'Category Codes Numbered Helper',
    'Type': 'Type',
    'Size': 'Size',
    'Unit': 'Unit',
    'Price': 'Price',
    'Active': 'Active',
    'Review Note': 'Review Note',
    'Row ID': 'Row ID',
    'Seq Number': 'Seq Number',
}
REQUIRED_SHEET_TITLES = ('Item', 'Category', 'Unit', 'Category Codes Numbered Helper', 'Active')
COMPARED_FIELDS = ('Item', 'Category', 'Type', 'Size', 'Unit', 'MaterialID', 'Active', 'Price')
CATALOG_CSV_REQUIRED = ('SmartsheetRowID', 'Item', 'MaterialID', 'modified_item_name')
MAPPING_CSV_COLUMNS = ('SheetID_SS', 'ColumnID_SS', 'Column_name_SS', 'MaterialID')


class CatalogRefreshError(Exception):
    """A catalog refresh step failed in a way that is explained to the caller."""


def generate_modified_item_name(item, size, unit):
    item = str(item).strip() if item is not None else ''
    size = str(size).strip() if size is not None else ''
    unit = str(unit).strip() if unit is not None else ''
    name = item
    if size:
        name += f' (Size - {size})'
    if unit:
        name += f' ({unit})'
    return name


def clean_filename(name):
    """Same file-name convention as the original attachment download: invalid characters become underscores."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(name or '').strip()).rstrip('. ')
    return name[:150] or 'Unnamed'


def cell_text(cell):
    if not cell:
        return ''
    display, value = cell.get('displayValue'), cell.get('value')
    if display not in (None, ''):
        return str(display).strip()
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def extract_catalog_records(sheet):
    """Convert the Smartsheet catalog sheet into catalog CSV records, resolving columns by title."""
    column_ids = {column['title'].strip().casefold(): column['id'] for column in sheet.get('columns', [])}
    missing = [title for title in REQUIRED_SHEET_TITLES if title.casefold() not in column_ids]
    if missing:
        raise CatalogRefreshError(f'The catalog sheet is missing the columns: {", ".join(missing)}.')
    records = []
    blank_rows = 0
    for row in sheet.get('rows', []):
        cells = {cell.get('columnId'): cell for cell in row.get('cells', [])}
        record = {'SmartsheetRowID': str(row['id'])}
        for csv_column, title in CATALOG_SHEET_TITLES.items():
            cell = cells.get(column_ids.get(title.casefold()))
            if csv_column == 'Active':
                record[csv_column] = 'True' if cell and cell.get('value') is True else 'False'
            else:
                record[csv_column] = cell_text(cell)
        if not record['Item'] and not record['MaterialID']:
            blank_rows += 1
            continue
        records.append(record)
    return records, blank_rows


def parse_csv(text, required_columns):
    reader = csv.DictReader(io.StringIO(text, newline=''))
    header = reader.fieldnames or []
    missing = [column for column in required_columns if column not in header]
    if missing:
        raise CatalogRefreshError(f'The CSV is missing the columns: {", ".join(missing)}.')
    return header, [{key: (value or '') for key, value in row.items() if key} for row in reader]


def append_csv_rows(storage, blob_name, required_columns, build_rows, attempts=10):
    """Append rows to a CSV blob, leaving existing content byte-for-byte unchanged.

    `build_rows(header, existing_rows)` returns the rows to add (and may raise CatalogRefreshError).
    The write is conditional on the blob not having changed since it was read, and is retried otherwise.
    Returns the number of rows added.
    """
    for _attempt in range(attempts):
        blob = storage.download(blob_name)
        has_bom = blob.data.startswith(codecs.BOM_UTF8)
        text = blob.data.decode('utf-8-sig')
        header, existing_rows = parse_csv(text, required_columns)
        new_rows = build_rows(header, existing_rows)
        if not new_rows:
            return 0
        newline = '\r\n' if '\r\n' in text else '\n'
        if text and not text.endswith('\n'):
            text += newline
        buffer = io.StringIO(newline='')
        writer = csv.writer(buffer, lineterminator=newline)
        for row in new_rows:
            writer.writerow([row.get(column, '') for column in header])
        try:
            storage.write_bytes(blob_name, (text + buffer.getvalue()).encode('utf-8-sig' if has_bom else 'utf-8'), 'text/csv; charset=utf-8', etag=blob.etag)
            return len(new_rows)
        except BlobConflictError:
            continue
    raise CatalogRefreshError(f'{blob_name} is being changed by someone else; try again.')


class _RunState:
    def __init__(self, target_sheet_id, mapping_rows):
        self.target_sheet_id = target_sheet_id
        self.mapping = {}
        self.occupied = {}
        for row in mapping_rows:
            material_id = row['MaterialID'].strip()
            key = (row['SheetID_SS'].strip(), row['ColumnID_SS'].strip())
            self.mapping.setdefault(material_id, key)
            self.occupied.setdefault(key, material_id)
        self.columns_by_id = {}
        self.columns_by_title = {}
        self.created_columns = 0
        self.image_names = None

    def load_columns(self, columns):
        for column in columns:
            self.register_column(column)

    def register_column(self, column):
        self.columns_by_id[str(column['id'])] = column
        self.columns_by_title[str(column['title']).strip().casefold()] = column


class CatalogRefresher:
    def __init__(self, storage, client, catalog_sheet_id, transaction_sheet_ids, catalog_blob, mapping_blob, attachments_folder):
        if not transaction_sheet_ids:
            raise CatalogRefreshError('No transaction sheets are configured.')
        self.storage = storage
        self.client = client
        self.catalog_sheet_id = catalog_sheet_id
        self.target_sheet_id = str(transaction_sheet_ids[-1])
        self.catalog_blob = catalog_blob
        self.mapping_blob = mapping_blob
        self.attachments_folder = attachments_folder

    def run(self):
        if self.target_sheet_id not in TRANSACTION_SHEET_COLUMNS:
            raise CatalogRefreshError(f'Transaction sheet {self.target_sheet_id} has no configured common-column mapping, so orders could not use its new columns.')
        records, blank_rows = extract_catalog_records(self.client.get_sheet(self.catalog_sheet_id))
        try:
            _header, catalog_rows = parse_csv(self.storage.read_text(self.catalog_blob), CATALOG_CSV_REQUIRED)
            _header, mapping_rows = parse_csv(self.storage.read_text(self.mapping_blob), MAPPING_CSV_COLUMNS)
        except BlobNotFoundError as error:
            raise CatalogRefreshError('The catalog CSV or material mapping CSV was not found in blob storage.') from error

        existing_by_id = {row['SmartsheetRowID'].strip(): row for row in catalog_rows}
        sheet_ids = {record['SmartsheetRowID'] for record in records}
        new_records = [record for record in records if record['SmartsheetRowID'] not in existing_by_id]
        differences = self._differences(records, existing_by_id, sheet_ids)

        existing_materials = {row['MaterialID'].strip() for row in catalog_rows}
        new_counts = Counter(record['MaterialID'] for record in new_records)
        state = _RunState(self.target_sheet_id, mapping_rows)
        items = []
        for record in new_records:
            item = {
                'material_id': record['MaterialID'],
                'item_name': record['Item'],
                'modified_item_name': generate_modified_item_name(record['Item'], record['Size'], record['Unit']),
                'sheet_id': self.target_sheet_id,
                'column_id': None,
                'column_status': None,
                'mapping_status': None,
                'attachments_found': 0,
                'attachments_uploaded': 0,
                'attachments_skipped': 0,
                'catalog_status': None,
                'status': 'failed',
            }
            items.append(item)
            problem = self._validate(record, existing_materials, new_counts)
            if problem:
                item.update(stage='validation', error=problem)
                continue
            self._process(record, item, state)

        return self._result(records, blank_rows, new_records, items, differences)

    @staticmethod
    def _validate(record, existing_materials, new_counts):
        missing = [field for field in ('Item', 'Category', 'Unit', 'MaterialID') if not record[field]]
        if missing:
            return f'Missing required values: {", ".join(missing)}.'
        if record['MaterialID'] in existing_materials:
            return f'MaterialID {record["MaterialID"]} already exists in the catalog CSV for a different row.'
        if new_counts[record['MaterialID']] > 1:
            return f'MaterialID {record["MaterialID"]} is used by more than one new catalog row.'
        return None

    @staticmethod
    def _differences(records, existing_by_id, sheet_ids):
        changed = []
        for record in records:
            existing = existing_by_id.get(record['SmartsheetRowID'])
            if existing:
                fields = [field for field in COMPARED_FIELDS if existing.get(field, '').strip() != record[field]]
                if fields:
                    changed.append({'smartsheet_row_id': record['SmartsheetRowID'], 'material_id': record['MaterialID'], 'changed_fields': fields})
        missing = [row_id for row_id in existing_by_id if row_id not in sheet_ids]
        return {'changed': changed, 'missing_from_sheet': missing}

    def _process(self, record, item, state):
        try:
            item['stage'] = 'column'
            if not state.columns_by_id:
                state.load_columns(self.client.get_columns(self.target_sheet_id))
            sheet_id, column_id, item['column_status'] = self._ensure_column(record, item['modified_item_name'], state)
            item.update(sheet_id=sheet_id, column_id=column_id)
            item['stage'] = 'mapping'
            item['mapping_status'] = self._ensure_mapping(record, item, state)
            item['stage'] = 'attachments'
            self._sync_attachments(record, item, state)
            item['stage'] = 'catalog'
            item['catalog_status'] = self._append_catalog(record, item['modified_item_name'])
            item['status'] = 'success'
            item.pop('stage')
        except (CatalogRefreshError, SmartsheetError, BlobStorageError) as error:
            item['error'] = str(error)
            logger.error('Catalog refresh failed for %s at %s: %s', record['MaterialID'], item['stage'], error)
        except Exception:
            item['error'] = 'Unexpected error; see the server log.'
            logger.exception('Catalog refresh failed unexpectedly for %s at %s', record['MaterialID'], item['stage'])

    def _ensure_column(self, record, title, state):
        material_id = record['MaterialID']
        mapped = state.mapping.get(material_id)
        if mapped:
            sheet_id, column_id = mapped
            if sheet_id == self.target_sheet_id and column_id not in state.columns_by_id:
                raise CatalogRefreshError(f'MaterialID {material_id} is mapped to column {column_id}, which no longer exists on sheet {sheet_id}.')
            return sheet_id, column_id, 'reused'
        existing = state.columns_by_title.get(title.casefold())
        if existing:
            column_id = str(existing['id'])
            owner = state.occupied.get((self.target_sheet_id, column_id))
            if owner and owner != material_id:
                raise CatalogRefreshError(f'A column titled "{title}" already exists and is mapped to MaterialID {owner}.')
            return self.target_sheet_id, column_id, 'reused'
        if len(state.columns_by_id) >= MAX_SHEET_COLUMNS:
            raise CatalogRefreshError(f'Transaction sheet {self.target_sheet_id} has no room for more columns ({MAX_SHEET_COLUMNS} maximum).')
        created = self.client.create_column(self.target_sheet_id, title, INSERT_INDEX + state.created_columns)
        state.created_columns += 1
        state.register_column({**created, 'title': created.get('title', title)})
        return self.target_sheet_id, str(created['id']), 'created'

    def _ensure_mapping(self, record, item, state):
        material_id = record['MaterialID']
        key = (item['sheet_id'], str(item['column_id']))

        def build_rows(_header, rows):
            for row in rows:
                if row['MaterialID'].strip() == material_id:
                    if (row['SheetID_SS'].strip(), row['ColumnID_SS'].strip()) != key:
                        raise CatalogRefreshError(f'MaterialID {material_id} is already mapped to a different column.')
                    return []
                if (row['SheetID_SS'].strip(), row['ColumnID_SS'].strip()) == key:
                    raise CatalogRefreshError(f'Column {key[1]} is already mapped to MaterialID {row["MaterialID"].strip()}.')
            return [{'SheetID_SS': key[0], 'ColumnID_SS': key[1], 'Column_name_SS': item['modified_item_name'], 'MaterialID': material_id}]

        added = append_csv_rows(self.storage, self.mapping_blob, MAPPING_CSV_COLUMNS, build_rows)
        state.mapping[material_id] = key
        state.occupied[key] = material_id
        return 'created' if added else 'existing'

    def _sync_attachments(self, record, item, state):
        attachments = sorted(self.client.get_row_attachments(self.catalog_sheet_id, record['SmartsheetRowID']), key=lambda attachment: int(attachment['id']))
        item['attachments_found'] = len(attachments)
        if not attachments:
            return
        if state.image_names is None:
            state.image_names = {name.casefold(): name for name in self.storage.list_files(self.attachments_folder)}
        stem = clean_filename(record['Item'])
        for number, attachment in enumerate(attachments, start=1):
            if attachment.get('attachmentType', 'FILE') != 'FILE':
                item['attachments_skipped'] += 1
                continue
            attachment_id = str(attachment['id'])
            extension = Path(attachment.get('name') or '').suffix or mimetypes.guess_extension(attachment.get('mimeType') or '') or '.bin'
            content = None
            collision = number
            while True:
                filename = f'{stem}{"" if collision == 1 else f"_{collision}"}{extension}'
                existing_name = state.image_names.get(filename.casefold())
                if existing_name:
                    if self.storage.get_metadata(f'{self.attachments_folder}/{existing_name}').get(ATTACHMENT_ID_METADATA) == attachment_id:
                        item['attachments_skipped'] += 1
                        break
                    collision += 1
                    continue
                if content is None:
                    details = self.client.get_attachment(self.catalog_sheet_id, attachment_id)
                    if not details.get('url'):
                        raise SmartsheetError(f'Smartsheet returned no download URL for attachment {attachment_id}.')
                    content = self.client.download(details['url'])
                try:
                    self.storage.write_bytes(
                        f'{self.attachments_folder}/{filename}',
                        content,
                        attachment.get('mimeType') or mimetypes.guess_type(filename)[0] or 'application/octet-stream',
                        overwrite=False,
                        metadata={ATTACHMENT_ID_METADATA: attachment_id},
                    )
                except BlobConflictError:
                    state.image_names[filename.casefold()] = filename
                    continue
                state.image_names[filename.casefold()] = filename
                item['attachments_uploaded'] += 1
                break

    def _append_catalog(self, record, modified_item_name):
        def build_rows(_header, rows):
            if any(row['SmartsheetRowID'].strip() == record['SmartsheetRowID'] for row in rows):
                return []
            if any(row['MaterialID'].strip() == record['MaterialID'] for row in rows):
                raise CatalogRefreshError(f'MaterialID {record["MaterialID"]} already exists in the catalog CSV for a different row.')
            return [{**record, 'modified_item_name': modified_item_name}]

        return 'created' if append_csv_rows(self.storage, self.catalog_blob, CATALOG_CSV_REQUIRED, build_rows) else 'existing'

    @staticmethod
    def _result(records, blank_rows, new_records, items, differences):
        succeeded = [item for item in items if item['status'] == 'success']
        failed = [item for item in items if item['status'] != 'success']
        summary = {
            'total_catalog_items': len(records),
            'existing_items': len(records) - len(new_records),
            'new_items_identified': len(new_records),
            'items_synchronized': len(succeeded),
            'columns_created': sum(item['column_status'] == 'created' for item in items),
            'columns_reused': sum(item['column_status'] == 'reused' for item in items),
            'mapping_entries_added': sum(item['mapping_status'] == 'created' for item in items),
            'attachments_found': sum(item['attachments_found'] for item in items),
            'attachments_uploaded': sum(item['attachments_uploaded'] for item in items),
            'attachments_skipped': sum(item['attachments_skipped'] for item in items),
            'failed_items': len(failed),
            'catalog_updated': any(item['catalog_status'] == 'created' for item in items),
            'blank_rows_ignored': blank_rows,
            'existing_items_changed': len(differences['changed']),
            'existing_items_missing_from_sheet': len(differences['missing_from_sheet']),
        }
        if not new_records:
            status, message = 'success', 'No new catalog items; no changes were required.'
        elif not failed:
            status, message = 'success', 'Catalog refresh completed.'
        elif succeeded:
            status, message = 'partial_success', 'Catalog refresh completed with errors; failed items will be retried on the next run.'
        else:
            status, message = 'failed', 'Catalog refresh failed; no new items were synchronized.'
        return {
            'status': status,
            'message': message,
            'summary': summary,
            'processed_items': items,
            'errors': [
                {'material_id': item['material_id'], 'item_name': item['item_name'], 'stage': item.get('stage'), 'message': item.get('error')}
                for item in failed
            ],
            'warnings': {
                'existing_items_changed': differences['changed'][:MAX_REPORTED_DIFFERENCES],
                'existing_items_missing_from_sheet': differences['missing_from_sheet'][:MAX_REPORTED_DIFFERENCES],
            },
        }
