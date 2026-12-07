"""Генерация полного Excel-отчёта по активности за все дни."""

from io import BytesIO

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side


def generate_excel_report(db_ref):
    rows_data = db_ref.get_all_days()
    if not rows_data:
        return None

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "История активности"

    ws.views.sheetView[0].showGridLines = True

    headers = ["Дата", "Время (Секунды)", "Время (Минуты)", "Время (Часы)"]
    ws.append(headers)

    header_font = Font(name="Arial", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="2C3E50", end_color="2C3E50", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center")

    for col_num in range(1, 5):
        cell = ws.cell(row=1, column=col_num)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment

    thin_border = Border(
        left=Side(style='thin', color='BDC3C7'),
        right=Side(style='thin', color='BDC3C7'),
        top=Side(style='thin', color='BDC3C7'),
        bottom=Side(style='thin', color='BDC3C7')
    )

    data_font = Font(name="Arial", size=10)
    center_align = Alignment(horizontal="center")
    right_align = Alignment(horizontal="right")

    for row_idx, (date_str, total_sec) in enumerate(rows_data, start=2):
        total_min = round(total_sec / 60, 1)
        total_hour = round(total_sec / 3600, 2)

        ws.append([date_str, total_sec, total_min, total_hour])

        ws.cell(row=row_idx, column=1).alignment = center_align
        ws.cell(row=row_idx, column=2).alignment = right_align
        ws.cell(row=row_idx, column=3).alignment = right_align
        ws.cell(row=row_idx, column=4).alignment = right_align

        ws.cell(row=row_idx, column=2).number_format = '#,##0'
        ws.cell(row=row_idx, column=3).number_format = '#,##0.0'
        ws.cell(row=row_idx, column=4).number_format = '#,##0.00'

        for col_num in range(1, 5):
            c = ws.cell(row=row_idx, column=col_num)
            c.font = data_font
            c.border = thin_border

    for col in ws.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = openpyxl.utils.get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = max(max_len + 3, 12)

    file_stream = BytesIO()
    wb.save(file_stream)
    file_stream.seek(0)
    return file_stream
