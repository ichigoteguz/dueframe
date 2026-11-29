import io

from openpyxl import Workbook

from .workbook import MONTHS


def synthetic_workbook(changed=None, label=None):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Sheet1'
    sheet['B1'] = 'Synthetic issuer'
    calendar_cells = {'B4': 'Close', 'B30': 'Due', 'C6': 'AutoPay', 'C18': 44.12,
                      'D27': 'Generates', 'E20': 44, 'F21': 20, 'G22': 0, 'H23': 24.25}
    for coordinate, value in calendar_cells.items():
        sheet[coordinate] = value
    for day in range(1, 32):
        sheet.cell(day + 2, 1, day)
    for col in range(2, 17):
        sheet.cell(2, col, label if col == 2 and label else f'Synthetic account {col}')
    sheet['A35'] = 2026
    for row, month in enumerate(MONTHS, 36):
        sheet.cell(row, 1, month)
        sheet.cell(row, 17, f'=SUM(B{row}:P{row})')
        for col in range(2, 17):
            index = (row - 36) * 15 + col - 2
            if index < 142:
                sheet.cell(row, col, 'Paid')
            elif index < 154:
                sheet.cell(row, col, 30 + index / 100)
    if changed:
        sheet[changed[0]] = changed[1]
    result = io.BytesIO()
    workbook.save(result)
    return result.getvalue()
