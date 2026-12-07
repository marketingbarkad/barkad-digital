from decimal import Decimal
from io import BytesIO
from pathlib import Path

from django.http import HttpResponse
from fpdf import FPDF
from fpdf.fonts import FontFace
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import access, sales
from .contracts import forbidden, missing
from .models import SitePrice


HEADINGS = ("Артикул", "Товар", "Ед.", "Цена, сом", "Мин. кол-во", "Кратность")
FONT_PATH = Path(__file__).with_name("print_fonts") / "NotoSans-Regular.ttf"
BURGUNDY = "801433"


def price_rows(site):
    prices = (SitePrice.objects.filter(site=site, product__active=True).order_by("product__sku")
              .values_list("product__sku", "product__name", "product__unit", "amount_minor", "multiple"))
    for sku, name, unit, amount, multiple in prices.iterator():
        yield sku, name, unit, Decimal(amount).scaleb(-2), multiple, multiple


def literal_text(cell, value):
    cell.value = ILLEGAL_CHARACTERS_RE.sub(" ", value)
    # openpyxl normally infers formulas and error cells from some strings.
    cell.data_type = "s"


def excel_price_list(site):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Прайс BARKAD"
    for number, width in enumerate((23, 58, 14, 16, 17, 15), start=1):
        sheet.column_dimensions[get_column_letter(number)].width = width
    sheet.freeze_panes = "A3"

    sheet.append([None] * len(HEADINGS))
    for cell, text in zip(sheet[1], (site.company.name, site.name)):
        literal_text(cell, text)
    sheet.append(HEADINGS)
    for cell in sheet[2]:
        cell.fill = PatternFill(fill_type="solid", fgColor=BURGUNDY)
        cell.font = Font(bold=True, color="FFFFFF")

    for index, row in enumerate(price_rows(site), start=3):
        for column, value in enumerate(row, start=1):
            cell = sheet.cell(index, column)
            if isinstance(value, str):
                literal_text(cell, value)
            else:
                cell.value = value
        sheet.cell(index, 4).number_format = "#,##0.00"

    sheet.auto_filter.ref = f"A2:F{sheet.max_row}"
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def pdf_price_list(site):
    pdf = FPDF()
    pdf.add_font("Noto Sans", fname=FONT_PATH)
    pdf.set_title("Оптовый прайс BARKAD")
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()
    pdf.set_font("Noto Sans", size=18)
    pdf.set_text_color(128, 20, 51)
    pdf.cell(text="Оптовый прайс BARKAD", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font_size(10)
    pdf.set_text_color(28, 28, 28)
    pdf.multi_cell(w=0, h=5, text=f"{site.company.name} · {site.name}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(5)

    heading_style = FontFace(color=(255, 255, 255), fill_color=(128, 20, 51))
    with pdf.table(col_widths=(31, 65, 17, 26, 30, 21), text_align=("L", "L", "L", "R", "R", "R"),
                   headings_style=heading_style, line_height=5, padding=1.2) as table:
        table.row(HEADINGS)
        for sku, name, unit, price, minimum, multiple in price_rows(site):
            table.row((sku, name, unit, f"{price:.2f}".replace(".", ","), str(minimum), str(multiple)))
    return bytes(pdf.output())


PRICE_LIST_FORMATS = {
    "xlsx": (excel_price_list, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "pdf": (pdf_price_list, "application/pdf"),
}


def download(user, site_id, file_format):
    if user.is_staff or access.staff_role(user):
        raise forbidden()
    if file_format not in PRICE_LIST_FORMATS:
        raise missing()
    site = sales.scoped_site(user, site_id)
    build, content_type = PRICE_LIST_FORMATS[file_format]
    response = HttpResponse(build(site), content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="barkad-price-list-{site.pk}.{file_format}"'
    response["Cache-Control"] = "private, no-store"
    return response
