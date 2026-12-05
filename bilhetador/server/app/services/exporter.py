"""Exportação de tabelas em CSV, Excel (.xlsx) e PDF com a identidade visual do painel."""
import csv
import hashlib
import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from fastapi import HTTPException
from fastapi.responses import Response, StreamingResponse

from app.services.periods import tz

FORMATS = ("csv", "xlsx", "pdf")
PDF_MAX_ROWS = 5000            # PDF é para leitura e arquivo; volumes maiores vão para Excel/CSV
VERDE = (0, 153, 93)
VERDE_ESCURO = (10, 95, 85)
CINZA = (107, 127, 122)


@dataclass
class Col:
    title: str
    kind: str = "text"      # text | int | money | pct | datetime | date
    width: float = 1.0      # peso relativo no PDF


def _neutralize(value):
    """Evita injeção de fórmulas em planilhas (CSV injection)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _fmt(value, kind: str) -> str:
    if value is None or value == "":
        return ""
    if kind == "money":
        return f"R$ {Decimal(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if kind == "int":
        return f"{int(value):,}".replace(",", ".")
    if kind == "pct":
        return f"{float(value):.1f}%".replace(".", ",")
    if kind == "datetime" and isinstance(value, datetime):
        return value.astimezone(tz()).strftime("%d/%m/%Y %H:%M:%S")
    if kind == "date" and isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, bool):
        return "Sim" if value else "Não"
    return str(value)


def _latin(text: str) -> str:
    """Fontes padrão do PDF cobrem latin-1 (acentos do português); troca o resto."""
    text = text.replace("—", "-").replace("–", "-").replace("…", "...").replace("•", "-")
    text = text.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    return text.encode("latin-1", "replace").decode("latin-1")


def check_format(fmt: str) -> str:
    if fmt not in FORMATS:
        raise HTTPException(422, f"Formato inválido. Use: {', '.join(FORMATS)}")
    return fmt


def export(fmt: str, *, filename: str, title: str, cols: Sequence[Col], rows: Iterable[Sequence],
           filters: dict[str, str] | None = None, author: str = "", summary: list[tuple[str, str]] | None = None):
    """Gera o arquivo no formato pedido. `filename` sem extensão."""
    check_format(fmt)
    if fmt == "csv":
        return _csv(filename, cols, rows)
    from app.services.branding import load

    brand = load()
    if fmt == "xlsx":
        return _xlsx(filename, title, cols, rows, filters or {}, author, summary or [], brand)
    return _pdf(filename, title, cols, rows, filters or {}, author, summary or [], brand)


def _csv(filename: str, cols: Sequence[Col], rows: Iterable[Sequence]) -> StreamingResponse:
    def gen():
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";")  # ; abre direto no Excel pt-BR
        buf.write("﻿")
        writer.writerow([c.title for c in cols])
        for row in rows:
            out = []
            for v, c in zip(row, cols, strict=False):
                if c.kind == "money" and v is not None:
                    v = f"{Decimal(v):.2f}".replace(".", ",")
                elif isinstance(v, datetime):
                    v = _fmt(v, "datetime")
                elif isinstance(v, bool):
                    v = "Sim" if v else "Não"
                out.append("" if v is None else _neutralize(v))
            writer.writerow(out)
            if buf.tell() > 64_000:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    return StreamingResponse(gen(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})


def _now_text() -> str:
    return datetime.now(tz()).strftime("%d/%m/%Y %H:%M")


def _xlsx(filename, title, cols, rows, filters, author, summary, brand) -> Response:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook(write_only=False)
    ws = wb.active
    ws.title = (title[:28] or "Relatório").replace("/", "-")
    ws.append([brand.org_name])
    ws["A1"].font = Font(bold=True, size=15, color="0A5F55")
    ws.append([brand.unit_name])
    ws["A2"].font = Font(bold=True, size=10, color="00995D")
    ws.append([title])
    ws["A3"].font = Font(bold=True, size=13, color="1F2D2A")
    ws.append([f"Emitido em {_now_text()}" + (f" por {author}" if author else "") + " · Bilhetador - gestão de impressão"])
    ws["A4"].font = Font(italic=True, color="6B7F7A")
    if brand.footer_text:
        ws.append([brand.footer_text])
        ws.cell(row=ws.max_row, column=1).font = Font(italic=True, size=8, color="6B7F7A")
    if brand.logo:
        from openpyxl.drawing.image import Image as XLImage

        logo = XLImage(io.BytesIO(brand.logo))
        ratio = 56 / logo.height
        logo.height, logo.width = 56, int(logo.width * ratio)
        ws.add_image(logo, f"{get_column_letter(max(2, len(cols)))}1")
    ws.append([])
    for k, v in filters.items():
        ws.append([f"{k}: {v}"])
    for k, v in summary:
        ws.append([f"{k}: {v}"])
    ws.append([])
    header_row = ws.max_row + 1
    ws.append([c.title for c in cols])
    fill = PatternFill("solid", fgColor="00995D")
    for cell in ws[header_row]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = fill
        cell.alignment = Alignment(vertical="center")
    widths = [len(c.title) for c in cols]
    count = 0
    for row in rows:
        out = []
        for i, (v, c) in enumerate(zip(row, cols, strict=False)):
            if isinstance(v, datetime):
                v = v.astimezone(tz()).replace(tzinfo=None)
            elif isinstance(v, Decimal):
                v = float(v)
            elif isinstance(v, str):
                v = _neutralize(v)
            out.append(v)
            widths[i] = min(60, max(widths[i], len(_fmt(v, c.kind)) if v is not None else 0))
        ws.append(out)
        count += 1
        r = ws.max_row
        for i, c in enumerate(cols, start=1):
            cell = ws.cell(row=r, column=i)
            if c.kind == "money":
                cell.number_format = 'R$ #,##0.00'
            elif c.kind == "int":
                cell.number_format = "#,##0"
            elif c.kind == "datetime":
                cell.number_format = "dd/mm/yyyy hh:mm:ss"
            elif c.kind == "date":
                cell.number_format = "dd/mm/yyyy"
            elif c.kind == "pct":
                cell.number_format = '0.0"%"'
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = max(10, w + 2)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    if count:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(cols))}{ws.max_row}"
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'})


def _pdf(filename, title, cols, rows, filters, author, summary, brand) -> Response:
    from fpdf import FPDF, FontFace

    body = []
    truncated = False
    for i, row in enumerate(rows):
        if i >= PDF_MAX_ROWS:
            truncated = True
            break
        body.append([_latin(_fmt(v, c.kind)) for v, c in zip(row, cols, strict=False)])
    digest = hashlib.sha256("\n".join("\t".join(r) for r in body).encode("latin-1", "replace")).hexdigest()
    generated = _now_text()

    logo = io.BytesIO(brand.logo) if brand.logo else None
    org, unit = _latin(brand.org_name), _latin(brand.unit_name)

    class Doc(FPDF):
        def header(self):
            self.set_fill_color(*VERDE)
            self.rect(0, 0, self.w, 2.5, "F")
            top, x = 7, self.l_margin
            if logo is not None:
                logo.seek(0)
                info = self.image(logo, x=x, y=top, h=14)
                x += info.rendered_width + 5
            else:   # marca tipográfica quando não há logo cadastrado
                self.set_fill_color(*VERDE)
                self.rect(x, top, 3, 14, "F")
                x += 6
            self.set_xy(x, top + 0.5)
            self.set_font("Helvetica", "B", 13)
            self.set_text_color(*VERDE_ESCURO)
            self.cell(0, 6, org)
            self.set_xy(x, top + 7)
            self.set_font("Helvetica", "B", 8.5)
            self.set_text_color(*VERDE)
            self.cell(0, 5, unit)
            # bloco de emissão à direita
            self.set_font("Helvetica", "", 7.5)
            self.set_text_color(*CINZA)
            for i, line in enumerate((f"Emitido em {generated}", f"Por: {author}" if author else "", "Bilhetador - gestão de impressão")):
                if line:
                    self.set_xy(self.w - self.r_margin - 70, top + 0.5 + i * 4.2)
                    self.cell(70, 4.2, _latin(line), align="R")
            self.set_draw_color(*VERDE)
            self.set_line_width(0.4)
            self.line(self.l_margin, top + 17, self.w - self.r_margin, top + 17)
            self.set_y(top + 19.5)
            self.set_font("Helvetica", "B", 12.5)
            self.set_text_color(31, 45, 42)
            self.cell(0, 6.5, _latin(title).upper() if self.page_no() == 1 else _latin(title), new_x="LMARGIN", new_y="NEXT")
            self.ln(1.5)

        def footer(self):
            self.set_y(-14)
            self.set_draw_color(210, 222, 218)
            self.set_line_width(0.2)
            self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
            self.ln(1)
            self.set_font("Helvetica", "B", 7)
            self.set_text_color(*VERDE_ESCURO)
            self.cell(0, 4, _latin(" - ".join(x for x in (brand.org_name, brand.unit_name, brand.footer_text) if x)),
                      new_x="LMARGIN", new_y="NEXT")
            self.set_font("Helvetica", "", 6.5)
            self.set_text_color(*CINZA)
            self.cell(0, 4, _latin(f"Integridade (SHA-256 do conteúdo): {digest[:40]}..."), align="L")
            self.cell(0, 4, f"Página {self.page_no()} de {{nb}}", align="R")

    landscape = len(cols) > 5
    pdf = Doc(orientation="L" if landscape else "P", unit="mm", format="A4")
    pdf.set_auto_page_break(True, margin=18)
    pdf.set_title(_latin(f"{title} - {brand.org_name}"))
    pdf.set_author(_latin(f"{brand.org_name} - {brand.unit_name}"))
    pdf.set_creator("Bilhetador")
    pdf.set_margins(10, 10, 10)
    pdf.alias_nb_pages()
    pdf.add_page()
    pdf.set_text_color(40, 60, 56)
    meta = [*filters.items(), *summary, ("Registros", f"{len(body)}" + (f" (limitado a {PDF_MAX_ROWS}; use Excel para tudo)" if truncated else ""))]
    pdf.set_font("Helvetica", "", 8)
    for k, v in meta:
        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(pdf.get_string_width(_latin(f"{k}: ")) + 1, 4.5, _latin(f"{k}: "))
        pdf.set_font("Helvetica", "", 8)
        pdf.cell(0, 4.5, _latin(str(v)), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    total_w = pdf.w - 20
    weights = sum(c.width for c in cols)
    col_widths = [total_w * c.width / weights for c in cols]
    aligns = ["RIGHT" if c.kind in ("int", "money", "pct") else "LEFT" for c in cols]
    pdf.set_font("Helvetica", "", 7.5)
    with pdf.table(col_widths=col_widths, text_align=aligns, line_height=4.2, borders_layout="HORIZONTAL_LINES",
                   cell_fill_color=(244, 247, 246), cell_fill_mode="ROWS", headings_style=FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=VERDE), repeat_headings=1,
                   first_row_as_headings=True) as table:
        head = table.row()
        for c in cols:
            head.cell(_latin(c.title))
        for r in body:
            row = table.row()
            for v in r:
                row.cell(v)
    if not body:
        pdf.ln(4)
        pdf.cell(0, 6, "Nenhum registro com os filtros informados.")
    # bloco de conferência / assinatura
    if pdf.get_y() > pdf.h - 48:
        pdf.add_page()
    pdf.ln(12)
    y = pdf.get_y()
    w = (pdf.w - 20 - 20) / 2
    pdf.set_draw_color(120, 135, 130)
    pdf.set_line_width(0.2)
    for i, label in enumerate((f"Responsável - {brand.unit_name}", "Conferido por / data")):
        x0 = 10 + i * (w + 20)
        pdf.line(x0, y + 10, x0 + w, y + 10)
        pdf.set_xy(x0, y + 11)
        pdf.set_font("Helvetica", "", 7.5)
        pdf.set_text_color(*CINZA)
        pdf.cell(w, 4, _latin(label), align="C")
    data = bytes(pdf.output())
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}.pdf"'})
