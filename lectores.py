"""Extracción de texto de adjuntos: PDF, Office (docx, pptx, xlsx), notebooks, ZIP y texto plano.

Solo biblioteca estándar, salvo pypdf para los PDF. Pensado para archivos que no son de confianza:
límites de tamaño y de número de entradas en ZIP y documentos Office (que también son ZIP).
El texto se reparte en «partes» para no desbordar el contexto del asistente.
"""
import csv
import io
import json
import re
import zipfile
from pathlib import PurePosixPath
from xml.etree import ElementTree

PART_CHARS = 8000                    # tamaño aproximado de cada parte devuelta al asistente
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_TOTAL = 60 * 1024 * 1024     # suma de tamaños descomprimidos permitida
MAX_MEMBER = 15 * 1024 * 1024        # tamaño máximo de un archivo dentro de un ZIP
MAX_ROWS = 2000                      # filas por hoja de cálculo

TEXT_EXTENSIONS = {
    '.txt', '.md', '.csv', '.tsv', '.json', '.xml', '.html', '.htm', '.css', '.js', '.ts', '.py', '.java',
    '.c', '.h', '.cpp', '.cs', '.php', '.rb', '.go', '.rs', '.kt', '.swift', '.sql', '.sh', '.bash', '.zsh',
    '.ps1', '.bat', '.yml', '.yaml', '.toml', '.ini', '.conf', '.cfg', '.log', '.env.example', '.tex', '.r',
    '.m', '.asm', '.vb', '.pl', '.lua', '.dockerfile', '.gitignore', '.properties', '.srt', '.vtt',
}
IMAGE_TYPES = {'image/png': 'png', 'image/jpeg': 'jpeg', 'image/gif': 'gif', 'image/webp': 'webp'}

_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
_A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
_S = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


class Unsupported(Exception):
    """El archivo no se puede convertir a texto (el mensaje se puede mostrar al usuario)."""


# --- ZIP con límites -----------------------------------------------------------

def open_zip(data):
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise Unsupported('El archivo está dañado o no es un ZIP válido.') from exc
    entries = archive.infolist()
    if len(entries) > MAX_ZIP_ENTRIES or sum(e.file_size for e in entries) > MAX_ZIP_TOTAL:
        raise Unsupported('El ZIP es demasiado grande para leerlo de forma segura.')
    return archive


def read_member(archive, name):
    try:
        with archive.open(name) as member:
            data = member.read(MAX_MEMBER + 1)  # no se fía del tamaño declarado
    except KeyError as exc:
        raise Unsupported(f'No existe «{name}» dentro del ZIP.') from exc
    if len(data) > MAX_MEMBER:
        raise Unsupported(f'«{name}» es demasiado grande para leerlo.')
    return data


def list_zip(data):
    archive = open_zip(data)
    return [{'ruta': e.filename, 'bytes': e.file_size} for e in archive.infolist() if not e.is_dir()]


def zip_member(data, name):
    return read_member(open_zip(data), name)


# --- Extractores: devuelven bloques [(etiqueta | None, texto)] -------------------

def text_blocks(data):
    for encoding in ('utf-8-sig', 'cp1252', 'latin-1'):
        try:
            return [(None, data.decode(encoding))]
        except UnicodeDecodeError:
            continue
    return [(None, data.decode('utf-8', errors='replace'))]


def pdf_blocks(data):
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise Unsupported('Falta la dependencia pypdf: reinstala con requirements.txt.') from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            reader.decrypt('')
        blocks = [(f'página {i}', page.extract_text() or '') for i, page in enumerate(reader.pages, 1)]
    except Exception as exc:
        raise Unsupported('No se pudo leer el PDF (dañado o protegido).') from exc
    if not any(text.strip() for _, text in blocks):
        raise Unsupported('El PDF no tiene texto (parece escaneado o hecho de imágenes). Ábrelo con el '
                          'enlace; si son imágenes sueltas, leer_adjunto puede mostrarlas.')
    return blocks


def docx_blocks(data):
    root = ElementTree.fromstring(read_member(open_zip(data), 'word/document.xml'))
    paragraphs = [''.join(t.text or '' for t in p.iter(_W + 't')) for p in root.iter(_W + 'p')]
    return [(None, '\n'.join(p for p in paragraphs if p.strip()))]


def pptx_blocks(data):
    archive = open_zip(data)
    slides = sorted((n for n in archive.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml', n)),
                    key=lambda n: int(re.search(r'(\d+)', n.rsplit('/', 1)[1]).group(1)))
    blocks = []
    for number, name in enumerate(slides, 1):
        root = ElementTree.fromstring(read_member(archive, name))
        lines = [''.join(t.text or '' for t in p.iter(_A + 't')) for p in root.iter(_A + 'p')]
        blocks.append((f'diapositiva {number}', '\n'.join(line for line in lines if line.strip())))
    return blocks


def xlsx_blocks(data):
    archive = open_zip(data)
    shared = []
    if 'xl/sharedStrings.xml' in archive.namelist():
        root = ElementTree.fromstring(read_member(archive, 'xl/sharedStrings.xml'))
        shared = [''.join(t.text or '' for t in si.iter(_S + 't')) for si in root.iter(_S + 'si')]
    sheets = sorted((n for n in archive.namelist() if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', n)),
                    key=lambda n: int(re.search(r'(\d+)\.xml$', n).group(1)))
    blocks = []
    for number, name in enumerate(sheets, 1):
        root = ElementTree.fromstring(read_member(archive, name))
        out = io.StringIO()
        writer = csv.writer(out, delimiter=';')
        for index, row in enumerate(root.iter(_S + 'row')):
            if index >= MAX_ROWS:
                out.write(f'… (más de {MAX_ROWS} filas, recortado)\n')
                break
            values = []
            for cell in row.iter(_S + 'c'):
                kind, value = cell.get('t'), cell.find(_S + 'v')
                if kind == 's' and value is not None and value.text and value.text.isdigit():
                    position = int(value.text)
                    values.append(shared[position] if position < len(shared) else '')
                elif kind == 'inlineStr':
                    values.append(''.join(t.text or '' for t in cell.iter(_S + 't')))
                else:
                    values.append(value.text if value is not None and value.text else '')
            writer.writerow(values)
        blocks.append((f'hoja {number}', out.getvalue()))
    return blocks


def ipynb_blocks(data):
    try:
        notebook = json.loads(data.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as exc:
        raise Unsupported('El notebook no es un JSON válido.') from exc
    parts = []
    for cell in notebook.get('cells', []):
        source = ''.join(cell.get('source', [])) if isinstance(cell.get('source'), list) else cell.get('source', '')
        if cell.get('cell_type') == 'code':
            parts.append(f'```python\n{source}\n```')
        elif source.strip():
            parts.append(source)
    return [(None, '\n\n'.join(parts))]


OFFICE = {
    '.docx': docx_blocks, '.pptx': pptx_blocks, '.xlsx': xlsx_blocks,
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': docx_blocks,
    'application/vnd.openxmlformats-officedocument.presentationml.presentation': pptx_blocks,
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': xlsx_blocks,
}


def is_zip(name, mime):
    return PurePosixPath(name.lower()).suffix == '.zip' or mime in ('application/zip', 'application/x-zip-compressed')


def extract(data, name, mime=''):
    """Convierte un archivo en bloques de texto según su tipo. Lanza Unsupported si no se puede."""
    suffix = PurePosixPath(name.lower()).suffix
    try:
        if mime == 'application/pdf' or suffix == '.pdf':
            return pdf_blocks(data)
        if suffix in OFFICE or mime in OFFICE:
            return (OFFICE.get(suffix) or OFFICE[mime])(data)
        if suffix == '.ipynb':
            return ipynb_blocks(data)
        if mime.startswith('text/') or suffix in TEXT_EXTENSIONS or name.lower() in ('makefile', 'dockerfile', 'readme'):
            return text_blocks(data)
    except ElementTree.ParseError as exc:
        raise Unsupported('El documento está dañado (XML no válido).') from exc
    if suffix in ('.doc', '.ppt', '.xls'):
        raise Unsupported('Formato antiguo de Office (.doc/.ppt/.xls): no se puede leer. Pide al profesor la '
                          'versión moderna o ábrelo con el enlace.')
    raise Unsupported(f'No sé leer este tipo de archivo ({mime or suffix or "desconocido"}). Ábrelo con el enlace.')


# --- Partes ----------------------------------------------------------------------

def paginate(blocks, limit=PART_CHARS):
    """Agrupa bloques consecutivos en partes de unos `limit` caracteres.

    Cada parte indica desde/hasta qué bloque (p. ej. página 3 a 5). Un bloque enorme se trocea.
    """
    pieces = []
    for label, text in blocks:
        text = re.sub(r'\n{3,}', '\n\n', (text or '').strip())
        if not text:
            continue
        for start in range(0, len(text), limit):
            pieces.append((label, text[start:start + limit]))
    parts, current, labels = [], [], []
    for label, text in pieces:
        if current and sum(len(t) for t in current) + len(text) > limit:
            parts.append((labels, current))
            current, labels = [], []
        current.append(f'--- {label} ---\n{text}' if label else text)
        labels.append(label)
    if current:
        parts.append((labels, current))
    result = []
    for labels, texts in parts:
        named = [label for label in labels if label]
        result.append({'desde': named[0] if named else None, 'hasta': named[-1] if named else None,
                       'texto': '\n\n'.join(texts)})
    return result or [{'desde': None, 'hasta': None, 'texto': ''}]
