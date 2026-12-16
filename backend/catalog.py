import csv
import hashlib
from decimal import Decimal, InvalidOperation


def parse_price(value, row_number):
    value = value.strip()
    if not value:
        return None
    try:
        price = Decimal(value.replace('$', '').replace(',', '').strip())
        if not price.is_finite() or price < 0 or price > Decimal('999999999.99') or price != price.quantize(Decimal('0.01')):
            raise ValueError(f'Invalid price on CSV row {row_number}.')
    except InvalidOperation as error:
        raise ValueError(f'Invalid price on CSV row {row_number}.') from error
    return float(price)


def load_catalog(source):
    """Parse the catalog from an open text stream (any iterable of CSV lines); the stream is closed afterwards."""
    categories = {}
    products = []
    seen = set()
    warnings = []
    with source:
        reader = csv.reader(source, strict=True)
        header = next(reader, None)
        columns = [column.strip().casefold() for column in (header or [])]
        smartsheet_columns = {'item', 'category', 'unit', 'size', 'price', 'active', 'materialid'}
        if smartsheet_columns.issubset(columns):
            indexes = {column: columns.index(column) for column in smartsheet_columns}
            for optional_column in ('modified_item_name', 'type'):
                if optional_column in columns:
                    indexes[optional_column] = columns.index(optional_column)
            for row_number, row in enumerate(reader, start=2):
                if not any(value.strip() for value in row):
                    continue
                row += [''] * (len(columns) - len(row))
                if len(row) > len(columns):
                    raise ValueError(f'CSV row {row_number} has more fields than the header.')
                values = {column: row[index].strip() for column, index in indexes.items()}
                active = values['active'].casefold()
                if active not in ('true', 'false', '1', '0', 'yes', 'no'):
                    raise ValueError(f'Invalid Active value on CSV row {row_number}.')
                if active in ('false', '0', 'no'):
                    continue
                name = values['item']
                category = values['category']
                unit = values['unit']
                material_id = values['materialid']
                if not all((name, category, unit, material_id)):
                    raise ValueError(f'Item, category, unit, and MaterialID are required on CSV row {row_number}.')
                if material_id in seen:
                    raise ValueError(f'Duplicate MaterialID on CSV row {row_number}.')
                seen.add(material_id)
                category_id = hashlib.sha256(category.casefold().encode()).hexdigest()[:20]
                categories.setdefault(category_id, {'id': category_id, 'name': category, 'description': '', 'image': ''})
                price = parse_price(values['price'], row_number)
                products.append({
                    'id': material_id,
                    'category': category_id,
                    'name': name,
                    'detail': '',
                    'image': '',
                    'image_name': name,
                    'unit': unit,
                    'size': values['size'],
                    'type': values.get('type', ''),
                    'price': price,
                    'free': price is None,
                })
            return {'categories': list(categories.values()), 'products': products, 'warnings': warnings}

        legacy_columns = columns[:6]
        if len(legacy_columns) < 6 or legacy_columns[:5] != ['item', 'category', 'unit', 'price', 'secondary unit'] or legacy_columns[5] not in ('price_s', 'price'):
            raise ValueError('CSV headers must use the SmartSheet catalog columns or Item, Category, Unit, Price, Secondary Unit, Price_S.')
        for row_number, row in enumerate(reader, start=2):
            if not any(value.strip() for value in row):
                continue
            if len(row) < 4:
                raise ValueError(f'Incomplete CSV row {row_number}.')
            row += [''] * (6 - len(row))
            name, category, unit, primary_price, secondary_unit, secondary_price = [value.strip() for value in row[:6]]
            if not name or not category or not unit:
                raise ValueError(f'Item, category, and unit are required on CSV row {row_number}.')
            if bool(secondary_unit) != bool(secondary_price):
                warnings.append(f'Row {row_number}: {name} has an incomplete secondary unit or price; that option is unavailable.')
                secondary_unit = ''
                secondary_price = ''
            category_id = hashlib.sha256(category.casefold().encode()).hexdigest()[:20]
            categories.setdefault(category_id, {'id': category_id, 'name': category, 'description': '', 'image': ''})
            for kind, option_unit, raw_price in [('primary', unit, primary_price), ('secondary', secondary_unit, secondary_price)]:
                if kind == 'secondary' and not option_unit:
                    continue
                identity = '\0'.join([category.casefold(), name.casefold(), kind])
                product_id = hashlib.sha256(identity.encode()).hexdigest()[:24]
                if product_id in seen:
                    warnings.append(f'Row {row_number}: {name} appears more than once in {category}; check the listed prices.')
                    identity += '\0' + '\0'.join(row[:6])
                    product_id = hashlib.sha256(identity.encode()).hexdigest()[:24]
                    duplicate_number = 2
                    while product_id in seen:
                        product_id = hashlib.sha256(f'{identity}\0{duplicate_number}'.encode()).hexdigest()[:24]
                        duplicate_number += 1
                seen.add(product_id)
                price = parse_price(raw_price, row_number)
                products.append({'id': product_id, 'category': category_id, 'name': name, 'detail': '', 'image': '', 'image_name': name, 'unit': option_unit, 'price': price, 'free': price is None})
    return {'categories': list(categories.values()), 'products': products, 'warnings': warnings}