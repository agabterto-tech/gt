"""Pré-visualização de etiquetas (ZPL e EPL) em PDF, feita no próprio servidor.

Impressoras térmicas (Zebra, Argox, Elgin...) não recebem uma página comum: recebem os comandos da
linguagem da etiqueta. Aqui esses comandos são desenhados numa imagem de 203 dpi, com textos, caixas,
gráficos (^GF, GW), códigos de barras e QR Code, e cada etiqueta vira uma página do PDF.

O resultado é uma aproximação fiel ao conteúdo (textos, posições, gráficos e códigos), não ao
pixel: as fontes internas da impressora são trocadas por uma fonte de tamanho equivalente.

O arquivo vem de fora (spool da fila), então tudo tem limite: tamanho da etiqueta, número de
etiquetas, número de campos, tamanho dos gráficos e da descompressão.
"""
from __future__ import annotations

import base64
import binascii
import io
import re
import zlib
from dataclasses import dataclass, field

from PIL import Image, ImageDraw, ImageFont, ImageOps

DPI = 203
MAX_DOTS = 4000           # ~50 cm: maior largura/altura aceita
MAX_LABELS = 100          # páginas no PDF
MAX_FIELDS = 2000         # campos por etiqueta
MAX_GRAPHIC = 4_000_000   # bytes de um gráfico depois de descomprimido
DEFAULT_W, DEFAULT_H = 812, 1218  # 4 x 6 pol. quando o arquivo não diz o tamanho

# fontes de bitmap da Zebra a 8 pontos/mm: (altura, largura) em pontos
ZPL_FONTS = {"A": (9, 5), "B": (11, 7), "C": (18, 10), "D": (18, 10), "E": (28, 15), "F": (26, 13),
             "G": (60, 40), "H": (21, 13), "0": (30, 0)}
EPL_FONTS = {"1": (12, 8), "2": (16, 10), "3": (20, 12), "4": (24, 14), "5": (48, 32)}
ROTATION = {"N": 0, "R": 90, "I": 180, "B": 270}  # sentido horário, como na impressora


def is_zpl(head: bytes) -> bool:
    return b"^XA" in head[:4096].upper()


def is_epl(head: bytes) -> bool:
    """EPL2: comandos de uma letra por linha, 'N' limpa o buffer e 'P' imprime."""
    lines = [ln.strip() for ln in head[:4096].replace(b"\r", b"").split(b"\n") if ln.strip()]
    if not lines:
        return False
    has_print = any(re.fullmatch(rb"P\d*(,\d+)?", ln) for ln in lines)
    has_draw = any(re.match(rb"(A|B|LO|LE|LW|X|GW|b)\d+,\d+,", ln) for ln in lines)
    return has_print and has_draw and any(ln == b"N" or re.fullmatch(rb"q\d+", ln) for ln in lines)


# ---------- desenho ----------
# Fonte com acentos: a da imagem Docker (fonts-dejavu-core), a do Windows ou outra comum no Linux.
FONT_CANDIDATES = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf",
                   "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
                   "/usr/share/fonts/truetype/freefont/FreeSans.ttf")
_font_path: list[str | None] = []


def _font_file() -> str | None:
    if not _font_path:
        import os

        _font_path.append(next((f for f in FONT_CANDIDATES if os.path.isfile(f)), None))
    return _font_path[0]


def _font(height: float) -> ImageFont.ImageFont:
    size = max(6, min(int(height), 600))
    path = _font_file()
    return ImageFont.truetype(path, size) if path else ImageFont.load_default(size=size)


def _drawable(text: str) -> str:
    """Sem fonte com acentos, tira o acento em vez de mostrar um quadrado (FARMÁCIA -> FARMACIA)."""
    if _font_file():
        return text
    import unicodedata

    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


@dataclass
class Canvas:
    width: int
    height: int
    img: Image.Image = field(init=False)
    fields: int = 0

    def __post_init__(self) -> None:
        self.width = max(50, min(self.width, MAX_DOTS))
        self.height = max(50, min(self.height, MAX_DOTS))
        self.img = Image.new("L", (self.width, self.height), 255)

    def paste(self, part: Image.Image, x: int, y: int, rotation: int = 0, reverse: bool | str = False) -> None:
        """Cola um campo (preto = 0) na etiqueta. reverse = ^FR / LE: inverte o que está embaixo."""
        self.fields += 1
        if self.fields > MAX_FIELDS:
            raise ValueError(f"Etiqueta com mais de {MAX_FIELDS} campos")
        if rotation:
            part = part.rotate(-rotation, expand=True, fillcolor=255)
        if reverse == "box":  # EPL 'R': fundo preto e texto branco no retângulo do campo
            self.img.paste(ImageOps.invert(part), (x, y))
        elif reverse:
            mask = ImageOps.invert(part)
            region = self.img.crop((x, y, x + part.width, y + part.height))
            self.img.paste(ImageOps.invert(region), (x, y), mask)
        else:
            self.img.paste(0, (x, y), ImageOps.invert(part))


def text_image(text: str, height: int, width: int = 0, block: tuple | None = None) -> Image.Image:
    """Texto preto em fundo branco. width escala a largura dos caracteres; block = (largura, linhas, espaço, alinhamento)."""
    font = _font(height * 0.85)  # a altura da Zebra inclui a perna das letras (g, j, q)
    text = _drawable(text[:500])
    lines = [text]
    align = "L"
    if block:
        bw, max_lines, _spacing, align = block
        lines = []
        for part in text.replace("\\&", "\n").split("\n"):
            words, cur = part.split(" "), ""
            for w in words:
                trial = f"{cur} {w}".strip()
                if cur and font.getlength(trial) > bw:
                    lines.append(cur)
                    cur = w
                else:
                    cur = trial
            lines.append(cur)
        lines = lines[:max(1, min(max_lines, 50))]
    ascent, descent = font.getmetrics()
    line_h = ascent + descent + (block[2] if block else 0)
    text_w = max((int(font.getlength(ln)) for ln in lines), default=1)
    box_w = max(1, min(block[0] if block else text_w, MAX_DOTS))
    img = Image.new("L", (box_w + 2, max(1, line_h * len(lines))), 255)
    draw = ImageDraw.Draw(img)
    for i, ln in enumerate(lines):
        lw = font.getlength(ln)
        x = (box_w - lw) / 2 if align == "C" else (box_w - lw) if align == "R" else 0
        draw.text((x, i * line_h + ascent), ln, font=font, fill=0, anchor="ls")
    if width and not block and width != height:
        # fonte 0 escalável: largura diferente da altura estica ou estreita os caracteres
        ratio = max(0.3, min(width / height, 3.0))
        img = img.resize((max(1, min(int(img.width * ratio), MAX_DOTS)), img.height))
    img.info["baseline"] = ascent
    return img


def bars_image(modules: str, module: int, height: int, caption: str | None, caption_h: int) -> Image.Image:
    module = max(1, min(module, 20))
    width = len(modules) * module
    total_h = height + (caption_h + 4 if caption else 0)
    img = Image.new("L", (max(1, width), max(1, total_h)), 255)
    draw = ImageDraw.Draw(img)
    for i, bit in enumerate(modules):
        if bit == "1":
            draw.rectangle((i * module, 0, (i + 1) * module - 1, height - 1), fill=0)
    if caption:
        font = _font(caption_h)
        draw.text((width / 2, height + 2), _drawable(caption), font=font, fill=0, anchor="ma")
    return img


def barcode_image(kind: str, data: str, module: int, height: int, caption: bool, ratio: float = 3.0) -> Image.Image:
    """Código de barras de verdade quando a biblioteca conhece o tipo; senão, uma caixa com o conteúdo."""
    import barcode
    from barcode.errors import BarcodeError

    height = max(10, min(height, MAX_DOTS))
    try:
        if kind == "code128":
            modules = barcode.get("code128", data).build()[0]
        elif kind == "code39":
            modules = barcode.get("code39", data.upper(), add_checksum=False).build()[0]
        elif kind in ("ean13", "ean8", "upca", "itf"):
            modules = barcode.get(kind, data).build()[0]
        else:
            raise BarcodeError(kind)
    except (BarcodeError, ValueError, TypeError, KeyError, IndexError):
        return placeholder_image(kind.upper(), data, height)
    return bars_image(modules, module, height, data if caption else None, max(14, module * 9))


def qr_image(data: str, magnification: int) -> Image.Image:
    import segno

    m = re.match(r"^[HQML][AM],", data)
    error = data[0].lower() if m else "m"
    payload = data[m.end():] if m else data
    try:
        qr = segno.make(payload or " ", error=error, micro=False)
    except (ValueError, segno.DataOverflowError):
        return placeholder_image("QR", payload, 120)
    mag = max(1, min(magnification, 20))
    size = len(qr.matrix)
    img = Image.new("L", (size * mag, size * mag), 255)
    draw = ImageDraw.Draw(img)
    for y, row in enumerate(qr.matrix):
        for x, dark in enumerate(row):
            if dark:
                draw.rectangle((x * mag, y * mag, (x + 1) * mag - 1, (y + 1) * mag - 1), fill=0)
    return img


def placeholder_image(kind: str, data: str, height: int) -> Image.Image:
    """Tipo de código que não é desenhado: caixa tracejada com o tipo e o conteúdo, para não sumir da etiqueta."""
    font = _font(18)
    label = _drawable(f"[{kind}] {data}"[:120])
    w = max(120, int(font.getlength(label)) + 12)
    h = max(40, min(height, 400))
    img = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(img)
    for x in range(0, w, 8):
        draw.line((x, 0, x + 4, 0), fill=0, width=2)
        draw.line((x, h - 1, x + 4, h - 1), fill=0, width=2)
    for y in range(0, h, 8):
        draw.line((0, y, 0, y + 4), fill=0, width=2)
        draw.line((w - 1, y, w - 1, y + 4), fill=0, width=2)
    draw.text((6, h / 2), label, font=font, fill=0, anchor="lm")
    return img


def bitmap_image(raw: bytes, bytes_per_row: int, one_is_black: bool = True) -> Image.Image | None:
    if bytes_per_row <= 0 or not raw:
        return None
    rows = len(raw) // bytes_per_row
    if rows <= 0 or bytes_per_row * 8 > MAX_DOTS or rows > MAX_DOTS:
        return None
    img = Image.frombytes("1", (bytes_per_row * 8, rows), raw[:rows * bytes_per_row])  # 1 = branco no modo "1"
    img = img.convert("L")
    return ImageOps.invert(img) if one_is_black else img


def _inflate(data: bytes) -> bytes:
    d = zlib.decompressobj()
    out = d.decompress(data, MAX_GRAPHIC)
    if d.unconsumed_tail:
        raise ValueError("Gráfico grande demais")
    return out


# ---------- ZPL ----------
_HEX = re.compile(r"[0-9A-Fa-f]")
_COUNTS = {**{c: i + 1 for i, c in enumerate("GHIJKLMNOPQRSTUVWXY")}, **{c: (i + 1) * 20 for i, c in enumerate("ghijklmnopqrstuvwxyz")}}


def decode_zpl_graphic(data: str, total: int, per_row: int) -> bytes:
    """Dados do ^GF/~DG: hexadecimal (com a compressão da Zebra) ou :Z64:/:B64: (base64, com ou sem zlib)."""
    data = data.strip()
    if data.startswith((":Z64:", ":B64:")):
        body = data[5:].split(":", 1)[0]
        try:
            raw = base64.b64decode(body + "=" * (-len(body) % 4))
        except binascii.Error:
            raise ValueError("Gráfico em base64 inválido") from None
        return _inflate(raw) if data.startswith(":Z64:") else raw[:MAX_GRAPHIC]
    if per_row <= 0:
        return b""
    row_hex = per_row * 2
    rows: list[str] = []
    cur, count = [], 0
    i = 0
    while i < len(data) and len(rows) * per_row < min(total or MAX_GRAPHIC, MAX_GRAPHIC):
        ch = data[i]
        i += 1
        if ch in _COUNTS:
            count += _COUNTS[ch]
            continue
        if _HEX.match(ch):
            cur.append(ch * (count or 1))
            count = 0
        elif ch == ",":
            cur.append("0" * max(0, row_hex - len("".join(cur))))
        elif ch == "!":
            cur.append("F" * max(0, row_hex - len("".join(cur))))
        elif ch == ":":
            if rows:
                rows.append(rows[-1])
            continue
        else:
            continue
        line = "".join(cur)
        while len(line) >= row_hex:
            rows.append(line[:row_hex])
            line = line[row_hex:]
        cur = [line] if line else []
    return bytes.fromhex("".join(rows))


@dataclass
class ZplState:
    home: tuple[int, int] = (0, 0)
    origin: tuple[int, int] = (0, 0)
    typeset: bool = False          # ^FT: y é a linha de base, não o topo
    font: tuple[str, str, int, int] = ("0", "N", 30, 0)
    default_font: tuple[str, int, int] = ("0", 30, 0)
    orientation: str = "N"
    block: tuple | None = None
    reverse: bool = False
    hex_char: str | None = None
    barcode: tuple | None = None
    by: tuple[int, float, int] = (2, 3.0, 10)
    utf8: bool = False


def _int(v: str | None, default: int) -> int:
    try:
        return int(float(v)) if v not in (None, "") else default
    except ValueError:
        return default


def _commands(text: str):
    """Quebra o ZPL em (comando, parâmetros). Os parâmetros vão até o próximo ^ ou ~ (^FD/^FV: só até o próximo ^)."""
    i, n = 0, len(text)
    while i < n:
        if text[i] not in "^~":
            i += 1
            continue
        prefix, code = text[i], text[i + 1:i + 3].upper()
        if prefix == "^" and code[:1] == "A":  # ^A traz o nome da fonte colado: ^A0N,30,20 / ^ADN
            code = "A"
        i += 1 + len(code)
        nxt = [q for q in (text.find("^", i), -1 if code in ("FD", "FV") else text.find("~", i)) if q >= 0]
        end = min(nxt) if nxt else n
        yield prefix + code, text[i:end]
        i = end


def render_zpl(data: bytes) -> list[Image.Image]:
    text = data.decode("latin-1")
    labels: list[Image.Image] = []
    graphics: dict[str, Image.Image] = {}
    st = ZplState()
    width, length = 0, 0
    pending: list = []  # campos desenhados quando a etiqueta fecha, para saber o tamanho dela

    def put(part, x, y, rot, rev, baseline=False):
        pending.append((part, x, y, rot, rev, baseline))

    for cmd, arg in _commands(text):
        p = arg.split(",")
        if cmd == "^XA":
            st, pending = ZplState(default_font=st.default_font, by=st.by, utf8=st.utf8, orientation=st.orientation), []
        elif cmd == "^XZ":
            labels.append(_flush(pending, width, length))
            pending = []
            if len(labels) >= MAX_LABELS:
                break
        elif cmd == "^PW":
            width = _int(p[0], width)
        elif cmd == "^LL":
            length = _int(p[0], length)
        elif cmd == "^LH":
            st.home = (_int(p[0], 0), _int(p[1] if len(p) > 1 else None, 0))
        elif cmd in ("^FO", "^FT"):
            st.origin = (_int(p[0], 0) + st.home[0], _int(p[1] if len(p) > 1 else None, 0) + st.home[1])
            st.typeset = cmd == "^FT"
        elif cmd == "^CF":
            name = (p[0] or "0")[:1].upper()
            base_h = ZPL_FONTS.get(name, (30, 0))[0]
            st.default_font = (name, _int(p[1] if len(p) > 1 else None, base_h), _int(p[2] if len(p) > 2 else None, 0))
        elif cmd == "^FW":
            st.orientation = (p[0] or "N")[:1].upper()
        elif cmd == "^A":
            name = (arg[:1] or "0").upper()
            rest = arg[1:].split(",")
            orient = (rest[0][:1] or st.orientation).upper() if rest else st.orientation
            base_h = ZPL_FONTS.get(name, (30, 0))[0]
            st.font = (name, orient, _int(rest[1] if len(rest) > 1 else None, base_h), _int(rest[2] if len(rest) > 2 else None, 0))
        elif cmd == "^FB":
            st.block = (_int(p[0], 0), _int(p[1] if len(p) > 1 else None, 1), _int(p[2] if len(p) > 2 else None, 0),
                        (p[3] if len(p) > 3 and p[3] else "L")[:1].upper())
        elif cmd == "^FR":
            st.reverse = True
        elif cmd == "^FH":
            st.hex_char = (arg[:1] or "_")
        elif cmd == "^CI":
            st.utf8 = _int(p[0], 0) == 28
        elif cmd == "^BY":
            st.by = (_int(p[0], 2), float(p[1]) if len(p) > 1 and p[1] else 3.0, _int(p[2] if len(p) > 2 else None, 10))
        elif cmd in ("^BC", "^B3", "^BE", "^B8", "^BU", "^B2", "^BQ", "^BX", "^B7", "^BO", "^BA", "^BK"):
            st.barcode = (cmd, p)
        elif cmd == "^GB":
            w, h, t = _int(p[0], 1), _int(p[1] if len(p) > 1 else None, 1), _int(p[2] if len(p) > 2 else None, 1)
            w, h = max(w, t), max(h, t)
            w, h, t = min(w, MAX_DOTS), min(h, MAX_DOTS), max(1, min(t, MAX_DOTS))
            box = Image.new("L", (w, h), 255)
            color = 0 if (p[3] if len(p) > 3 and p[3] else "B").upper() == "B" else 255
            ImageDraw.Draw(box).rectangle((0, 0, w - 1, h - 1), outline=color, width=t)
            put(box, *st.origin, 0, st.reverse, st.typeset)
        elif cmd == "^GC":
            d, t = min(_int(p[0], 3), MAX_DOTS), _int(p[1] if len(p) > 1 else None, 1)
            circ = Image.new("L", (d, d), 255)
            ImageDraw.Draw(circ).ellipse((0, 0, d - 1, d - 1), outline=0, width=max(1, t))
            put(circ, *st.origin, 0, st.reverse, st.typeset)
        elif cmd == "^GF":
            fmt = (p[0] or "A").upper()
            total, per_row = _int(p[2] if len(p) > 2 else None, 0), _int(p[3] if len(p) > 3 else None, 0)
            body = ",".join(p[4:]) if len(p) > 4 else ""
            raw = (body.encode("latin-1")[:total] if fmt == "B" else decode_zpl_graphic(body, total, per_row))
            img = bitmap_image(raw, per_row)
            if img is not None:
                put(img, *st.origin, 0, st.reverse, st.typeset)
        elif cmd == "~DG":
            name, total, per_row = (p[0] or "").upper(), _int(p[1] if len(p) > 1 else None, 0), _int(p[2] if len(p) > 2 else None, 0)
            img = bitmap_image(decode_zpl_graphic(",".join(p[3:]), total, per_row), per_row)
            if img is not None and len(graphics) < 50:
                graphics[name.split(":")[-1]] = img
        elif cmd == "^XG":
            name = (p[0] or "").upper().split(":")[-1]
            if name in graphics:
                put(graphics[name], *st.origin, 0, st.reverse, st.typeset)
        elif cmd in ("^FD", "^FV"):
            value = arg
            if st.hex_char:
                hc = re.escape(st.hex_char)
                raw = re.sub(hc + r"([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), value)
                value = raw.encode("latin-1", "replace").decode("utf-8" if st.utf8 else "latin-1", "replace")
            elif st.utf8:
                value = value.encode("latin-1", "replace").decode("utf-8", "replace")
            _zpl_field(st, value, put)
        elif cmd == "^FS":
            st.block, st.reverse, st.hex_char, st.barcode, st.typeset = None, False, None, None, False
            st.font = (st.default_font[0], st.orientation, st.default_font[1], st.default_font[2])
    if pending:  # arquivo cortado sem ^XZ: mostra o que veio
        labels.append(_flush(pending, width, length))
    return [img for img in labels if img is not None][:MAX_LABELS]


def _zpl_field(st: ZplState, value: str, put) -> None:
    x, y = st.origin
    if st.barcode:
        cmd, p = st.barcode
        orient = ((p[0] if p and p[0] else st.orientation)[:1]).upper()
        rot = ROTATION.get(orient, 0)
        module, ratio, by_h = st.by
        if cmd == "^BQ":
            mag = _int(p[2] if len(p) > 2 else None, 2)
            put(qr_image(value, mag), x, y, 0, st.reverse, st.typeset)
            return
        kind = {"^BC": "code128", "^B3": "code39", "^BE": "ean13", "^B8": "ean8", "^BU": "upca", "^B2": "itf"}.get(cmd)
        idx_h, idx_line = {"^BC": (1, 2), "^B3": (2, 3), "^B2": (1, 2)}.get(cmd, (1, 2))
        height = _int(p[idx_h] if len(p) > idx_h else None, by_h)
        caption = (p[idx_line] if len(p) > idx_line and p[idx_line] else "Y").upper() == "Y"
        clean = re.sub(r">[0-9:;<=]", "", value) if cmd == "^BC" else value
        if kind:
            img = barcode_image(kind, clean, module, height, caption, ratio)
        else:
            names = {"^BX": "DataMatrix", "^B7": "PDF417", "^BO": "Aztec", "^BA": "Code93", "^BK": "Codabar"}
            img = placeholder_image(names.get(cmd, cmd), clean, height)
        put(img, x, y, rot, st.reverse, st.typeset)
        return
    name, orient, height, width = st.font
    height = max(6, min(height, 600))
    img = text_image(value, height, width if name == "0" else 0, st.block)
    put(img, x, y, ROTATION.get(orient, 0), st.reverse, st.typeset and not st.block)


def _flush(pending: list, width: int, length: int) -> Image.Image | None:
    if not pending:
        return None
    parts = []
    for part, x, y, rot, rev, baseline in pending:
        w, h = (part.height, part.width) if rot in (90, 270) else (part.width, part.height)
        top = y - (part.info.get("baseline", h) if not rot else h) if baseline else y
        parts.append((part, x, max(0, top), rot, rev, w, h))
    if not width:
        width = max((x + w for _, x, _, _, _, w, _ in parts), default=DEFAULT_W) + 16
    if not length:
        length = max((y + h for _, _, y, _, _, _, h in parts), default=DEFAULT_H) + 16
    canvas = Canvas(width, length)
    for part, x, y, rot, rev, _, _ in parts:
        canvas.paste(part, x, y, rot, rev)
    return canvas.img


# ---------- EPL ----------
_EPL_BARCODES = {"1": "code128", "1A": "code128", "1B": "code128", "1C": "code128", "3": "code39", "3C": "code39",
                 "E30": "ean13", "E80": "ean8", "UA0": "upca", "2": "itf"}


def _epl_args(line: str) -> list[str]:
    """Separa por vírgula respeitando o texto entre aspas (com \\" dentro)."""
    out, cur, quoted, i = [], "", False, 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and quoted and i + 1 < len(line):
            cur += line[i + 1]
            i += 2
            continue
        if ch == '"':
            quoted = not quoted
        elif ch == "," and not quoted:
            out.append(cur)
            cur = ""
        else:
            cur += ch
        i += 1
    out.append(cur)
    return out


def render_epl(data: bytes) -> list[Image.Image]:
    labels: list[Image.Image] = []
    width, length = 0, 0
    pending: list = []
    pos, n = 0, len(data)
    while pos < n:
        line_start = pos
        nl = data.find(b"\n", pos)
        end = n if nl < 0 else nl
        raw_line = data[pos:end].rstrip(b"\r")
        pos = end + 1
        line = raw_line.decode("latin-1")
        m = re.match(r"^(A|B|b|LO|LE|LW|LS|X|GW|q|Q|P|N)(.*)$", line)
        if not m:
            continue
        cmd, rest = m.groups()
        a = _epl_args(rest)
        try:
            if cmd == "N":
                pending = []
            elif cmd == "q":
                width = _int(a[0], width)
            elif cmd == "Q":
                length = _int(a[0], length)
            elif cmd == "P":
                labels.append(_flush(pending, width, length))
                pending = []
                if len(labels) >= MAX_LABELS:
                    break
            elif cmd == "A" and len(a) >= 8:
                x, y, rot, font = _int(a[0], 0), _int(a[1], 0), _int(a[2], 0) % 4, a[3]
                hmul, vmul, reverse = max(1, _int(a[4], 1)), max(1, _int(a[5], 1)), "box" if a[6].upper() == "R" else False
                fh, fw = EPL_FONTS.get(font, (24, 14))
                value = ",".join(a[7:])
                img = text_image(value, fh * vmul)
                img = img.resize((max(1, min(fw * hmul * max(1, len(value)), MAX_DOTS)), img.height))
                pending.append((img, x, y, rot * 90, reverse, False))
            elif cmd == "B" and len(a) >= 9:
                x, y, rot, kind = _int(a[0], 0), _int(a[1], 0), _int(a[2], 0) % 4, a[3].upper()
                narrow, height, human = _int(a[4], 2), _int(a[6], 50), a[7].upper() == "B"
                value = ",".join(a[8:])
                if kind in _EPL_BARCODES:
                    img = barcode_image(_EPL_BARCODES[kind], value, narrow, height, human)
                else:
                    img = placeholder_image(f"EPL {kind}", value, height)
                pending.append((img, x, y, rot * 90, False, False))
            elif cmd == "b" and len(a) >= 4:
                x, y = _int(a[0], 0), _int(a[1], 0)
                value = a[-1]
                kind = a[2].upper()
                img = qr_image(value, 4) if kind == "Q" else placeholder_image(f"EPL {kind}", value, 120)
                pending.append((img, x, y, 0, False, False))
            elif cmd in ("LO", "LE", "LW") and len(a) >= 4:
                x, y = _int(a[0], 0), _int(a[1], 0)
                w, h = max(1, min(_int(a[2], 1), MAX_DOTS)), max(1, min(_int(a[3], 1), MAX_DOTS))
                bar = Image.new("L", (w, h), 0)
                pending.append((bar, x, y, 0, cmd == "LE", False))
            elif cmd == "X" and len(a) >= 5:
                x1, y1, t, x2, y2 = (_int(v, 0) for v in a[:5])
                w, h = max(1, min(x2 - x1, MAX_DOTS)), max(1, min(y2 - y1, MAX_DOTS))
                box = Image.new("L", (w, h), 255)
                ImageDraw.Draw(box).rectangle((0, 0, w - 1, h - 1), outline=0, width=max(1, min(t, MAX_DOTS)))
                pending.append((box, x1, y1, 0, False, False))
            elif cmd == "GW" and len(a) >= 4:
                x, y, per_row, rows = _int(a[0], 0), _int(a[1], 0), _int(a[2], 0), _int(a[3], 0)
                # os dados binários vêm logo depois da 4ª vírgula, na mesma "linha", e podem conter \n
                start = line_start
                for _ in range(4):
                    start = data.index(b",", start) + 1
                size = max(0, min(per_row * rows, MAX_GRAPHIC))
                raw = data[start:start + size]
                pos = start + size
                img = bitmap_image(raw, per_row, one_is_black=False)  # no EPL o bit 0 é o ponto preto
                if img is not None:
                    pending.append((img, x, y, 0, False, False))
        except (ValueError, IndexError):
            continue
    if pending:
        labels.append(_flush(pending, width, length))
    return [img for img in labels if img is not None][:MAX_LABELS]


# ---------- PDF ----------
def to_pdf(fmt: str, data: bytes) -> bytes:
    """Desenha as etiquetas e devolve o PDF. ValueError quando não há nada para mostrar."""
    from fpdf import FPDF

    try:
        pages = render_zpl(data) if fmt == "zpl" else render_epl(data)
    except ValueError:
        raise
    except Exception as exc:  # arquivo malformado: vira "falhou" com o motivo, sem derrubar o app
        raise ValueError(f"Etiqueta não pôde ser desenhada: {type(exc).__name__}") from exc
    if not pages:
        raise ValueError("Nenhuma etiqueta encontrada no arquivo")
    pdf = FPDF(unit="mm")
    pdf.set_auto_page_break(False)
    pdf.set_creator("Bilhetador")
    for img in pages:
        w_mm, h_mm = img.width * 25.4 / DPI, img.height * 25.4 / DPI
        pdf.add_page(format=(w_mm, h_mm))
        buf = io.BytesIO()
        img.point(lambda v: 0 if v < 128 else 255).save(buf, format="PNG")  # tons de cinza: o PNG de 1 bit sai torto no fpdf2
        buf.seek(0)
        pdf.image(buf, x=0, y=0, w=w_mm, h=h_mm)
    return bytes(pdf.output())
