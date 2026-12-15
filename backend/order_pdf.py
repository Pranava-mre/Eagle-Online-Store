from datetime import datetime
from io import BytesIO
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape


def create_order_pdf(order, category_groups, created_at=None, logo_path=None):
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=14 * mm,
        leftMargin=14 * mm,
        topMargin=13 * mm,
        bottomMargin=14 * mm,
        title='Equipment request',
        author='Eagle Abatement & Demolition LLC',
    )
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name='InvoiceCompany', parent=styles['Normal'], alignment=TA_CENTER, fontName='Helvetica-Bold', fontSize=13, leading=16, textColor=colors.HexColor('#24367d')))
    styles.add(ParagraphStyle(name='InvoiceTitle', parent=styles['Title'], alignment=TA_CENTER, fontName='Helvetica-Bold', fontSize=20, leading=24, spaceAfter=2))
    styles.add(ParagraphStyle(name='InvoiceMeta', parent=styles['Normal'], alignment=TA_CENTER, fontSize=9, textColor=colors.HexColor('#667085'), spaceAfter=10))
    styles.add(ParagraphStyle(name='InvoiceLabel', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=9, leading=12))
    styles.add(ParagraphStyle(name='InvoiceValue', parent=styles['Normal'], fontSize=9, leading=12, wordWrap='CJK'))
    styles.add(ParagraphStyle(name='InvoiceCell', parent=styles['Normal'], fontSize=8, leading=10, wordWrap='CJK'))
    styles.add(ParagraphStyle(name='InvoiceCellRight', parent=styles['InvoiceCell'], alignment=TA_RIGHT))
    styles.add(ParagraphStyle(name='InvoiceHeaderCell', parent=styles['InvoiceCell'], fontName='Helvetica-Bold', textColor=colors.white))
    styles.add(ParagraphStyle(name='InvoiceCategory', parent=styles['InvoiceCell'], fontName='Helvetica-Bold', fontSize=9, leading=11))

    created = created_at or datetime.now()
    company = Paragraph('Eagle Abatement &amp; Demolition LLC', styles['InvoiceCompany'])
    logo = None
    if logo_path and Path(logo_path).is_file():
        try:
            logo = Image(str(logo_path), width=36 * mm, height=20 * mm, kind='proportional')
        except (OSError, TypeError, ValueError):
            logo = None
    if logo:
        header = Table([[logo, company]], colWidths=[42 * mm, 138 * mm], hAlign='LEFT')
        header.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (1, 0), (1, 0), 'CENTER'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ]))
        story = [header]
    else:
        story = [company]
    story.extend([
        Paragraph('Equipment request', styles['InvoiceTitle']),
        Paragraph(created.strftime('%b %d, %Y'), styles['InvoiceMeta']),
    ])
    detail_rows = []
    for label, key in (
        ('Foreman', 'foreman'),
        ('Job', 'project'),
        ('Ready by', 'neededBy'),
        ('Pickup or delivery', 'fulfillment'),
    ):
        detail_rows.append([
            Paragraph(escape(label), styles['InvoiceLabel']),
            Paragraph(escape(order.get(key, '')), styles['InvoiceValue']),
        ])
    details = Table(detail_rows, colWidths=[30 * mm, 150 * mm], hAlign='LEFT')
    details.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    story.extend([details, Spacer(1, 7 * mm)])

    notes = order.get('notes', '').strip()
    address = order.get('address', '').strip()
    if notes or address:
        note_rows = []
        if address:
            note_rows.append([Paragraph('<b>Delivery location</b>', styles['InvoiceLabel']), Paragraph(escape(address).replace('\n', '<br/>'), styles['InvoiceValue'])])
        if notes:
            note_rows.append([Paragraph('<b>Foreman notes</b>', styles['InvoiceLabel']), Paragraph(escape(notes).replace('\n', '<br/>'), styles['InvoiceValue'])])
        notes_table = Table(note_rows, colWidths=[30 * mm, 150 * mm], hAlign='LEFT')
        notes_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f0f2f8')),
            ('BOX', (0, 0), (-1, -1), .5, colors.HexColor('#cbd2e5')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('RIGHTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.extend([notes_table, Spacer(1, 6 * mm)])

    headers = ('Item name', 'Qty', 'Unit', 'Size', 'Qty picked up', 'Qty received')
    table_data = [[Paragraph(escape(value), styles['InvoiceHeaderCell']) for value in headers]]
    category_row_indexes = []
    for group in category_groups:
        category_row_indexes.append(len(table_data))
        table_data.append([Paragraph(escape(group['name']), styles['InvoiceCategory'])] + [''] * 5)
        for item in group['items']:
            table_data.append([
                Paragraph(escape(item['name']), styles['InvoiceCell']),
                Paragraph(str(item['quantity']), styles['InvoiceCellRight']),
                Paragraph(escape(item['unit']), styles['InvoiceCell']),
                Paragraph(escape(item.get('size', '')), styles['InvoiceCell']),
                '',
                '',
            ])
    widths = [69 * mm, 14 * mm, 21 * mm, 20 * mm, 27 * mm, 27 * mm]
    item_table = Table(table_data, colWidths=widths, repeatRows=1, hAlign='LEFT')
    commands = [
        ('GRID', (0, 0), (-1, -1), .4, colors.HexColor('#7d8495')),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#24367d')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
        ('ALIGN', (4, 0), (5, -1), 'CENTER'),
    ]
    for row_index in category_row_indexes:
        commands.extend([
            ('SPAN', (0, row_index), (-1, row_index)),
            ('BACKGROUND', (0, row_index), (-1, row_index), colors.HexColor('#f0f2f8')),
        ])
    item_table.setStyle(TableStyle(commands))
    story.append(item_table)
    document.build(story)
    return buffer.getvalue()