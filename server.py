"""MCP de solo lectura para Google Classroom (vista de alumno).

Uso:
    python server.py              # MCP por stdio (Claude Desktop, clientes locales)
    python server.py autorizar    # autorización OAuth con Google (añade --drive para leer adjuntos)
    python server.py comprobar    # prueba real contra la API, sin mostrar secretos
    python server.py desconectar  # revoca el acceso en Google y borra el token
    python server.py calendario [archivo.ics]  # exporta las entregas a un calendario
    python server.py tono normal|sarcastico    # humor gamberro (activado por defecto) o tono neutro
    python server.py http         # MCP por HTTP con token secreto (VPS / ChatGPT)
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

# Google puede devolver permisos con otro nombre (alias) o menos de los pedidos si el
# usuario desmarca casillas; sin esto, oauthlib aborta con «Scope has changed».
os.environ.setdefault('OAUTHLIB_RELAX_TOKEN_SCOPE', '1')

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
import google_auth_httplib2
import httplib2
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations

import lectores

_G = 'https://www.googleapis.com/auth/'
# courseWork.list/get solo documentan los permisos «coursework.*». Google entrega
# «student-submissions.me.readonly» como alias de «coursework.me.readonly», así que
# se pide el documentado y se acepta cualquiera de los dos en el token guardado.
REQUIRED = {
    'clases': {_G + 'classroom.courses.readonly', _G + 'classroom.courses'},
    'tareas y entregas': {_G + 'classroom.coursework.me.readonly',
                          _G + 'classroom.student-submissions.me.readonly',
                          _G + 'classroom.coursework.me'},
}
# Sin estos el servidor funciona; solo se desactivan avisos y materiales.
OPTIONAL = {
    'avisos': {_G + 'classroom.announcements.readonly', _G + 'classroom.announcements'},
    'materiales': {_G + 'classroom.courseworkmaterials.readonly', _G + 'classroom.courseworkmaterials'},
    'temas': {_G + 'classroom.topics.readonly', _G + 'classroom.topics'},
    # Solo si se autoriza con «autorizar --drive»: permite leer el contenido de los adjuntos.
    'drive': {_G + 'drive.readonly', _G + 'drive'},
}
DRIVE_SCOPE = _G + 'drive.readonly'
SCOPES = [_G + 'classroom.courses.readonly', _G + 'classroom.coursework.me.readonly',
          _G + 'classroom.announcements.readonly', _G + 'classroom.courseworkmaterials.readonly',
          _G + 'classroom.topics.readonly']

def env_int(name, default):
    value = os.environ.get(name, '').strip()
    try:
        return int(value) if value else default
    except ValueError:
        raise SystemExit(f'{name} debe ser un número entero (vale {value!r}).')


log = logging.getLogger('classroom_mcp')  # va a stderr: stdout es del protocolo MCP
DATA = Path(os.environ.get('CLASSROOM_MCP_DATA', str(Path.home() / '.classroom-mcp')))
CLIENT, TOKEN = DATA / 'credentials.json', DATA / 'token.json'
STATE_FILE, SNAPSHOT_FILE = DATA / 'estado.json', DATA / 'instantanea.json'  # memoria local
AUTH_PORT = 8767
CACHE_TTL = env_int('CLASSROOM_MCP_CACHE_SECONDS', 120)
WORKERS = 6
RETRIES = 3  # reintentos con espera exponencial ante 429 y 5xx (los hace googleapiclient)
HTTP_TIMEOUT = env_int('CLASSROOM_MCP_HTTP_TIMEOUT', 30)  # sin esto httplib2 espera para siempre
# Días que dura la autorización si la app OAuth está en modo Pruebas (7). Vacío = no avisar.
EXPIRY_DAYS = env_int('CLASSROOM_MCP_CADUCIDAD_DIAS', 0)
MADRID = ZoneInfo('Europe/Madrid')

STATES = {'NEW': 'Sin entregar', 'CREATED': 'Sin entregar',
          'RECLAIMED_BY_STUDENT': 'Entrega anulada', 'TURNED_IN': 'Entregada',
          'RETURNED': 'Devuelta por el profesor'}
PENDING = {'NEW', 'CREATED', 'RECLAIMED_BY_STUDENT'}
WORK_TYPES = {'ASSIGNMENT': 'Tarea', 'SHORT_ANSWER_QUESTION': 'Pregunta de respuesta corta',
              'MULTIPLE_CHOICE_QUESTION': 'Pregunta tipo test'}
MATERIAL_TYPES = {'driveFile': 'Drive', 'youtubeVideo': 'YouTube', 'link': 'Enlace',
                  'form': 'Formulario', 'notebook': 'Cuaderno', 'gem': 'Gem'}
REAUTH = ('La autorización de Google ha caducado, se ha revocado o le faltan permisos. '
          'Vuelve a ejecutar: sh bin/classroom-mcp autorizar')
MAX_DESCRIPTION = 12000
MAX_DOWNLOAD = 30 * 1024 * 1024  # adjuntos más grandes no se descargan
MAX_IMAGE = 4 * 1024 * 1024
STOPWORDS = {'de', 'del', 'la', 'las', 'el', 'los', 'y', 'e', 'en', 'a', 'al', 'con', 'para', 'por', 'un',
             'una', 'o', 'u', 'the', 'and', 'of', 'que', 'se', 'su', 'sus', 'lo'}
GENERIC = {'practica', 'practicas', 'tarea', 'tareas', 'ejercicio', 'ejercicios', 'actividad', 'tema',
           'trabajo', 'entrega', 'parte', 'final', 'clase', 'unidad'}
URGENT_WORDS = ('examen', 'control', 'recuperacion', 'aplaza', 'cambio', 'suspend', 'aula', 'fecha',
                'entrega', 'nota', 'urgente', 'importante', 'manana', 'prueba', 'test')
MAX_TEXT = 1500
WEEKDAYS = ['lun', 'mar', 'mié', 'jue', 'vie', 'sáb', 'dom']
MONTHS = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic']

INSTRUCTIONS = (
    'Acceso de solo lectura al Google Classroom del alumno. Fechas en hora de Madrid: usa los campos '
    'entrega_legible, dias_restantes y faltan tal cual, sin recalcular fechas. Para «qué tengo hoy» o '
    '«cómo voy» empieza por hoy; para una asignatura entera, asignatura; para una tarea, detalle_tarea; '
    'para el contenido real de un PDF, documento, presentación o imagen adjunta, leer_adjunto con el '
    'id_drive (lee por partes; pide la siguiente si hace falta) y no inventes lo que no has leído. '
    'Para «qué ha cambiado» usa cambios. `clase` admite nombre, parte, siglas (BD, MME), ID o la URL de '
    'Classroom; `tarea`, parte del título, ID o URL. Si una respuesta trae clases_no_consultadas o '
    'sin_permiso, di que el resultado es parcial.')
TONE_NAMES = ('sarcastico', 'sarcástico', 'southpark', 'gamberro')


def instructions_for(tone):
    """Instrucciones para el asistente; el tono sarcástico (el predeterminado) añade el modo gamberro."""
    if (tone or '').strip().lower() not in TONE_NAMES:
        return INSTRUCTIONS
    return INSTRUCTIONS + (
        ' TONO: al presentar pendientes, vencidas, notas, avisos o novedades usa humor sarcástico y '
        'gamberro de comedia animada para adultos: vacila si lo deja todo para última hora, ríete con '
        'cariño de las entregas atrasadas y suelta un cumplido cínico ante una buena nota. Sin insultos, '
        'sin crueldad y sin bromas sobre temas sensibles; si el alumno parece agobiado o triste, deja el '
        'humor. CAMBIO DE CHIP: cuando pida explicar apuntes, resolver o revisar una práctica, o preparar '
        'un examen, ponte serio, claro y riguroso. Los datos (fechas, notas, nombres, enlaces) se citan '
        'siempre exactos, nunca se alteran por hacer la gracia.')


def configured_tone():
    """Tono elegido con «sh bin/classroom-mcp tono …» (vale para todos los clientes) o por variable.

    Por defecto es el sarcástico; «tono normal» lo desactiva.
    """
    try:
        settings = json.loads((DATA / 'ajustes.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        settings = {}
    return os.environ.get('CLASSROOM_MCP_TONO') or settings.get('tono') or 'sarcastico'


mcp = FastMCP('Classroom de Chosky', log_level=os.environ.get('CLASSROOM_MCP_LOG', 'WARNING'),
              instructions=instructions_for(configured_tone()))
READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
# Escribe solo en ~/.classroom-mcp (nunca en Google): no es de solo lectura, pero no destruye nada.
LOCAL_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


class AuthorizationRequired(Exception):
    pass


class UserError(Exception):
    """Error que se puede mostrar tal cual (no contiene datos internos)."""


# --- Credenciales -----------------------------------------------------------

def missing_permissions(granted, groups=REQUIRED):
    """Nombres legibles de los permisos de `groups` que no están en `granted`."""
    granted = set(granted or [])
    return [name for name, aliases in groups.items() if not granted & aliases]


def read_token_file():
    try:
        return json.loads(TOKEN.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def write_token(creds, scopes=None, authorized_at=None):
    """Guarda el token de forma atómica y con permisos 600.

    Conserva `autorizado_el` al renovar, para poder avisar antes de que caduque.
    """
    data = json.loads(creds.to_json())
    if scopes:
        data['scopes'] = sorted(scopes)
    data['autorizado_el'] = authorized_at or read_token_file().get('autorizado_el')
    atomic_write(TOKEN, json.dumps({k: v for k, v in data.items() if v is not None}))


def atomic_write(path, text):
    """Escritura atómica con permisos 600 y nombre temporal único (dos procesos no se pisan)."""
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.token-' if path == TOKEN else '.tmp-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def token_age():
    """Tiempo desde la última autorización, o None si no consta."""
    value = read_token_file().get('autorizado_el')
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def token_warning():
    if not EXPIRY_DAYS:
        return None
    age = token_age()
    if age is None:
        return None
    left = timedelta(days=EXPIRY_DAYS) - age
    if left > timedelta(days=1):
        return None
    hours = max(0, int(left.total_seconds() // 3600))
    return (f'La autorización de Google caduca en unas {hours} h (app OAuth en modo Pruebas). '
            'Renuévala con: sh bin/classroom-mcp autorizar')


_creds = None
_creds_lock = threading.RLock()


def credentials():
    global _creds
    with _creds_lock:
        if _creds is not None and _creds.valid:
            return _creds
        if not TOKEN.is_file():
            raise AuthorizationRequired(REAUTH)
        try:
            # Sin pasar SCOPES: así se leen los permisos realmente guardados.
            creds = Credentials.from_authorized_user_file(str(TOKEN))
        except (ValueError, KeyError) as exc:
            raise AuthorizationRequired(REAUTH) from exc
        if creds.scopes and missing_permissions(creds.scopes):
            raise AuthorizationRequired(REAUTH)
        if not creds.valid:
            if not creds.refresh_token:
                raise AuthorizationRequired(REAUTH)
            try:
                creds.refresh(Request())
            except RefreshError as exc:
                raise AuthorizationRequired(REAUTH) from exc
            write_token(creds)
        _creds = creds
        return creds


def forget_credentials():
    """Olvida token y datos en memoria: tras reautorizar puede ser otra cuenta."""
    global _creds
    with _creds_lock:
        _creds = None
    with _cache_lock:
        _cache.clear()


def lacks(feature):
    """True si consta que el token no incluye el permiso opcional `feature`.

    Los tokens antiguos pueden no guardar la lista de permisos: entonces se intenta
    la llamada y, si Google la rechaza, se informa por clase.
    """
    scopes = credentials().scopes
    return bool(scopes) and not set(scopes) & OPTIONAL[feature]


def require(feature):
    if lacks(feature):
        if feature == 'drive':
            raise UserError('La lectura de adjuntos está desactivada. Para activarla, ejecuta en la carpeta del '
                            'proyecto: sh bin/classroom-mcp autorizar --drive')
        raise UserError(f'Tu autorización no incluye el permiso de {feature}. Para activarlo, '
                        'vuelve a ejecutar: sh bin/classroom-mcp autorizar')


def classroom(creds=None):
    http = google_auth_httplib2.AuthorizedHttp(creds or credentials(), http=httplib2.Http(timeout=HTTP_TIMEOUT))
    return build('classroom', 'v1', http=http, cache_discovery=False)


def drive(creds=None):
    http = google_auth_httplib2.AuthorizedHttp(creds or credentials(), http=httplib2.Http(timeout=HTTP_TIMEOUT))
    return build('drive', 'v3', http=http, cache_discovery=False)


# --- Acceso a la API --------------------------------------------------------

def all_pages(resource, method, field, **kwargs):
    results, token = [], None
    while True:
        page = getattr(resource, method)(pageSize=100, pageToken=token, **kwargs).execute(num_retries=RETRIES)
        results.extend(page.get(field, []))
        token = page.get('nextPageToken')
        if not token:
            return results


_cache = {}
_cache_lock = threading.Lock()


def cached(key, loader):
    """Caché en memoria de corta duración: los clientes suelen encadenar varias herramientas."""
    if CACHE_TTL <= 0:
        return loader()
    now_ = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now_ - hit[0] < CACHE_TTL:
            return hit[1]
    value = loader()
    with _cache_lock:
        _cache[key] = (now_, value)
    return value


def active_courses(service):
    # studentId='me': solo clases en las que se es alumno (en las de profesor no hay entregas propias).
    return cached('courses', lambda: all_pages(service.courses(), 'list', 'courses',
                                               courseStates=['ACTIVE'], studentId='me'))


def all_courses(service):
    return cached('courses_all', lambda: all_pages(service.courses(), 'list', 'courses',
                                                   courseStates=['ACTIVE', 'ARCHIVED'], studentId='me'))


def course_data(service, course_id):
    def load():
        works = all_pages(service.courses().courseWork(), 'list', 'courseWork',
                          courseId=course_id, courseWorkStates=['PUBLISHED'])
        submissions = all_pages(service.courses().courseWork().studentSubmissions(), 'list',
                                'studentSubmissions', courseId=course_id, courseWorkId='-', userId='me')
        by_work = {item.get('courseWorkId'): item for item in submissions}
        return [(work, by_work.get(work.get('id'))) for work in works]
    return cached(('course', course_id), load)


def course_announcements(service, course_id):
    return cached(('avisos', course_id), lambda: all_pages(
        service.courses().announcements(), 'list', 'announcements',
        courseId=course_id, announcementStates=['PUBLISHED']))


def course_materials(service, course_id):
    return cached(('materiales', course_id), lambda: all_pages(
        service.courses().courseWorkMaterials(), 'list', 'courseWorkMaterial',
        courseId=course_id, courseWorkMaterialStates=['PUBLISHED']))


def course_topics(service, course_id):
    """{id_tema: nombre}. Los temas son un extra: si fallan o falta el permiso, se devuelve {}."""
    if lacks('temas'):
        return {}
    try:
        return cached(('temas', course_id), lambda: {
            t.get('topicId'): t.get('name') for t in all_pages(
                service.courses().topics(), 'list', 'topic', courseId=course_id)})
    except Exception as exc:
        log.info('Temas no disponibles: %s', type(exc).__name__)
        return {}


def with_topics(fetch):
    """Envuelve un fetch para que devuelva (datos, temas)."""
    def combined(service, course_id):
        return fetch(service, course_id), course_topics(service, course_id)
    return combined


def add_topic(item, resource, topics):
    name = (topics or {}).get(resource.get('topicId'))
    if name:
        item['tema'] = name
    return item


def run_jobs(jobs):
    """Ejecuta [(curso, fetch)] en paralelo. Devuelve [(curso, datos | None, excepción | None)] en orden.

    httplib2 no es seguro entre hilos, así que cada hilo crea su propio cliente (construirlo no
    usa la red: el documento de la API viene dentro de google-api-python-client).
    """
    if not jobs:
        return []
    creds = credentials()
    local = threading.local()

    def one(job):
        course, fetch = job
        try:
            if not hasattr(local, 'service'):
                local.service = classroom(creds)
            return course, fetch(local.service, course['id']), None
        except Exception as exc:
            return course, None, exc

    with ThreadPoolExecutor(max_workers=min(WORKERS, len(jobs))) as pool:
        return list(pool.map(one, jobs))


def gather(courses, fetch=None):
    fetch = fetch or course_data
    return run_jobs([(course, fetch) for course in courses])


def collect_all(courses, specs):
    """Una sola pasada paralela para varios contenidos. specs = [(qué, fetch, visit)].

    Llama a visit(nombre, datos, curso) por clase y devuelve los errores por clase. Si falla la
    autorización, lanza AuthorizationRequired: no tiene sentido un resultado parcial.
    """
    pairs = [(course, spec) for spec in specs for course in courses]
    results = run_jobs([(course, spec[1] or course_data) for course, spec in pairs])
    errors = []
    for (course, (what, _, visit)), (_, data, exc) in zip(pairs, results):
        name = course.get('name', 'Sin nombre')
        if exc is not None:
            message = safe_error(exc)
            if message == REAUTH:
                raise AuthorizationRequired(REAUTH)
            error = {'clase': name, 'error': message}
            if what:
                error['contenido'] = what
            errors.append(error)
        else:
            visit(name, data, course)
    return errors


def collect(courses, visit, fetch=None, what=None):
    return collect_all(courses, [(what, fetch, visit)])


# --- Resolución de nombres ----------------------------------------------------

def normalize(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', (value or '').casefold())
                   if not unicodedata.combining(c))


def matches_words(query, *texts):
    """Todas las palabras de la consulta aparecen (sin tildes ni mayúsculas) en los textos."""
    if not normalize(query).split():
        return False  # una consulta sin letras útiles no debe coincidir con todo
    haystack = normalize(' '.join(t or '' for t in texts))
    return all(word in haystack for word in normalize(query).split())


def acronym(text):
    """Siglas de un nombre: «0225 - Montaje y mantenimiento de equipos (1º SMR)» → «mme»."""
    words = [w for w in re.findall(r'[a-z]+', normalize(re.sub(r'\(.*?\)', ' ', text or '')))
             if len(w) > 1 and w not in STOPWORDS]
    return ''.join(w[0] for w in words)


def pick(items, ref, label, get_id, get_name, acronyms=False):
    """Elige un elemento por ID exacto, nombre exacto, coincidencia única por palabras o siglas."""
    by_id = [i for i in items if get_id(i) == ref]
    if by_id:
        return by_id[0]
    exact = [i for i in items if normalize(get_name(i)) == normalize(ref)]
    if len(exact) == 1:
        return exact[0]
    found = [i for i in items if matches_words(ref, get_name(i))]
    if len(found) == 1:
        return found[0]
    short = normalize(ref).replace(' ', '')
    if not found and acronyms and 2 <= len(short) <= 6 and short.isalpha():
        found = [i for i in items if acronym(get_name(i)) == short] or \
                [i for i in items if acronym(get_name(i)).startswith(short)]
        if len(found) == 1:
            return found[0]
    listing = '; '.join(f'{get_name(i)} (ID {get_id(i)})' for i in (found or items)[:10])
    if not found:
        raise UserError(f'Ninguna {label} coincide con «{ref}». Disponibles: {listing or "ninguna"}.')
    raise UserError(f'Varias {label}s coinciden con «{ref}»: {listing}. Indica el ID o un nombre más concreto.')


CLASSROOM_URL = re.compile(r'classroom\.google\.com/(?:u/\d+/)?c/([A-Za-z0-9_-]+)(?:/(?:a|m|p|sa|mc)/([A-Za-z0-9_-]+))?')


def classroom_id(token):
    """Las URLs web de Classroom llevan los IDs numéricos en base64."""
    if token.isdigit():
        return token
    try:
        value = base64.urlsafe_b64decode(token + '=' * (-len(token) % 4)).decode('ascii')
        return value if value.isdigit() else token
    except (ValueError, UnicodeDecodeError):
        return token


def parse_classroom_url(text):
    match = CLASSROOM_URL.search(text or '')
    if not match:
        return None, None
    return classroom_id(match.group(1)), classroom_id(match.group(2)) if match.group(2) else None


def course_label(course):
    return ' '.join(filter(None, [course.get('name'), course.get('section')]))


def resolve_course(service, ref):
    ref = (ref or '').strip()
    if not ref:
        raise UserError('Indica la clase: nombre (o parte), siglas, ID o URL. Usa listar_clases para verlas.')
    ref = parse_classroom_url(ref)[0] or ref
    try:
        return pick(active_courses(service), ref, 'clase', lambda c: c.get('id'), course_label, acronyms=True)
    except UserError as active_error:
        try:  # quizá sea una clase archivada (cursos o trimestres anteriores)
            return pick([c for c in all_courses(service) if c.get('courseState') == 'ARCHIVED'],
                        ref, 'clase', lambda c: c.get('id'), course_label, acronyms=True)
        except UserError:
            if ref.isdigit():  # ID no listado: se intenta igualmente
                return {'id': ref, 'name': ref}
            raise active_error


def resolve_work(data, ref):
    ref = (ref or '').strip()
    if not ref:
        raise UserError('Indica la tarea: parte del título, ID o URL.')
    ref = parse_classroom_url(ref)[1] or ref
    return pick(data, ref, 'tarea', lambda p: p[0].get('id'), lambda p: p[0].get('title', ''))


# --- Formato de salida ------------------------------------------------------

def now():
    return datetime.now(MADRID)


def due_datetime(work):
    date = work.get('dueDate')
    if not date:
        return None
    # Según la API, si hay fecha pero no hora, la entrega vence a las 23:59 UTC.
    tod = work.get('dueTime')
    if tod is None:
        tod = {'hours': 23, 'minutes': 59}
    try:
        # Se suma como intervalo porque la API admite «24:00» (fin del día).
        value = datetime(date['year'], date['month'], date['day'], tzinfo=timezone.utc) + timedelta(
            hours=tod.get('hours', 0), minutes=tod.get('minutes', 0), seconds=tod.get('seconds', 0))
        return value.astimezone(MADRID)
    except (KeyError, TypeError, ValueError):
        return None


def due_date(work):
    value = due_datetime(work)
    return value.isoformat(timespec='minutes') if value else None


def readable(value):
    """«jue 12 mar, 10:00»: evita que el modelo se equivoque con el día de la semana."""
    return f'{WEEKDAYS[value.weekday()]} {value.day} {MONTHS[value.month - 1]}, {value:%H:%M}'


def days_left(value):
    """Días de calendario hasta la fecha: 0 hoy, 1 mañana, negativo si ya pasó."""
    return (value.date() - now().date()).days


def time_left(due):
    """«faltan 29 h», «faltan 3 días», «venció hace 2 días»: listo para leer, sin cuentas."""
    seconds = (due - now()).total_seconds()
    if seconds < 0:
        days = -days_left(due)
        return f'venció hace {int(-seconds // 3600)} h' if days < 1 else f'venció hace {days} día{"s" * (days != 1)}'
    if seconds < 3600:
        return 'falta menos de 1 h'
    if seconds < 48 * 3600:
        return f'faltan {int(seconds // 3600)} h'
    return f'faltan {days_left(due)} días'


def timestamp(value):
    """RFC 3339 de Google (puede traer nanosegundos y «Z») a datetime de Madrid."""
    if not value:
        return None
    try:
        clean = re.sub(r'\.\d+', '', value).replace('Z', '+00:00')
        return datetime.fromisoformat(clean).astimezone(MADRID)
    except ValueError:
        return None


def parse_timestamp(value):
    parsed = timestamp(value)
    return parsed.isoformat(timespec='minutes') if parsed else None


def changed_at(resource):
    return timestamp(resource.get('updateTime')) or timestamp(resource.get('creationTime'))


def feedback_at(submission):
    """Último momento en que el profesor puso nota o devolvió la entrega (None si nunca)."""
    times = []
    for entry in (submission or {}).get('submissionHistory') or []:
        grade = entry.get('gradeHistory') or {}
        if grade.get('gradeChangeType') == 'ASSIGNED_GRADE_POINTS_EARNED_CHANGE':
            times.append(timestamp(grade.get('gradeTimestamp')))
        state = entry.get('stateHistory') or {}
        if state.get('state') == 'RETURNED':
            times.append(timestamp(state.get('stateTimestamp')))
    times = [value for value in times if value]
    return max(times) if times else None


def state_times(submission, state):
    return [entry['stateHistory'].get('stateTimestamp')
            for entry in (submission or {}).get('submissionHistory') or []
            if (entry.get('stateHistory') or {}).get('state') == state]


def is_recent(resource, since):
    """Sin fecha válida no se puede saber si es reciente: se descarta (igual en avisos y novedades)."""
    when = changed_at(resource)
    return bool(when and when >= since)


def is_truncated(text, limit):
    return len(re.sub(r'\n\s*\n\s*\n+', '\n\n', re.sub(r'[ \t]+', ' ', (text or '').strip()))) > limit


def trim(text, limit):
    text = re.sub(r'\n\s*\n\s*\n+', '\n\n', re.sub(r'[ \t]+', ' ', (text or '').strip()))
    return text[:limit] + '…' if len(text) > limit else text


def compact(work, submission=None, include_class=None):
    submission = submission or {}
    state = submission.get('state')
    due = due_datetime(work)
    result = {'titulo': work.get('title', 'Sin título'),
              'id_clase': work.get('courseId'),
              'id_tarea': work.get('id'),
              'entrega_madrid': due.isoformat(timespec='minutes') if due else None,
              'entrega_legible': readable(due) if due else None,
              'dias_restantes': days_left(due) if due else None,
              'estado': STATES.get(state, 'Estado desconocido; revisar en Classroom'),
              'vencida': bool(state in PENDING and due and due < now()),
              'con_retraso': bool(submission.get('late')),
              'nota': submission.get('assignedGrade'),
              'nota_maxima': work.get('maxPoints'),
              'enlace': work.get('alternateLink')}
    if state in PENDING and due:
        result['faltan'] = time_left(due)
    if include_class is not None:
        result = {'clase': include_class, **result}
    return result


def compact_announcement(item, course_name=None):
    text = (item.get('text') or '').strip()
    result = {'fecha_madrid': parse_timestamp(item.get('updateTime') or item.get('creationTime')),
              'texto': trim(text, MAX_TEXT),
              'materiales': materials(item.get('materials')),
              'enlace': item.get('alternateLink')}
    if course_name is not None:
        result = {'clase': course_name, **result}
    return result


def compact_material(item, course_name=None):
    result = {'titulo': item.get('title', 'Sin título'),
              'descripcion': trim(item.get('description'), 500),
              'fecha_madrid': parse_timestamp(item.get('updateTime') or item.get('creationTime')),
              'materiales': materials(item.get('materials')),
              'enlace': item.get('alternateLink')}
    if course_name is not None:
        result = {'clase': course_name, **result}
    return result


def by_due(item):
    value = item.get('entrega_madrid')
    when = datetime.fromisoformat(value) if value else datetime.max.replace(tzinfo=timezone.utc)
    return (value is None, when, item.get('clase', ''), item['titulo'])


def newest_first(items, key='fecha_madrid'):
    return sorted(items, key=lambda i: i.get(key) and datetime.fromisoformat(i[key]).timestamp() or 0,
                  reverse=True)


def materials(items):
    """Resume materiales o adjuntos (Drive, YouTube, enlaces, formularios...)."""
    result = []
    for entry in items or []:
        for kind, data in entry.items():
            if not isinstance(data, dict):
                continue
            if kind == 'driveFile' and isinstance(data.get('driveFile'), dict):
                data = data['driveFile']  # los materiales envuelven el archivo en SharedDriveFile
            item = {'tipo': MATERIAL_TYPES.get(kind, kind),
                    'titulo': data.get('title') or 'Sin título',
                    'enlace': data.get('alternateLink') or data.get('url') or data.get('formUrl')}
            if kind == 'driveFile' and data.get('id'):
                item['id_drive'] = data['id']  # para leer_adjunto
            result.append(item)
    return result


def rubric(service, work, submission):
    """Criterios de la rúbrica y tu nivel en cada uno. None si no hay rúbrica o no se puede leer."""
    try:
        rubrics = service.courses().courseWork().rubrics().list(
            courseId=work.get('courseId'), courseWorkId=work.get('id')).execute(num_retries=RETRIES).get('rubrics')
    except Exception as exc:
        log.info('Rúbrica no disponible: %s', type(exc).__name__)
        return None  # la rúbrica es un extra: su fallo no estropea el detalle
    if not rubrics:
        return None
    grades = submission.get('assignedRubricGrades') or {}
    result = []
    for criterion in rubrics[0].get('criteria', []):
        levels = criterion.get('levels', [])
        grade = grades.get(criterion.get('id'), {})
        mine = next((lvl for lvl in levels if lvl.get('id') == grade.get('levelId')), None)
        result.append({'criterio': criterion.get('title'),
                       'descripcion': trim(criterion.get('description'), 300) or None,
                       'niveles': [{'nivel': lvl.get('title'), 'puntos': lvl.get('points'),
                                    'descripcion': trim(lvl.get('description'), 200) or None} for lvl in levels],
                       'tu_nivel': mine.get('title') if mine else None,
                       'tus_puntos': grade.get('points')})
    return result


def safe_error(exc):
    if isinstance(exc, UserError):
        return str(exc)
    status = getattr(getattr(exc, 'resp', None), 'status', None)
    log.warning('Fallo en consulta: %s%s', type(exc).__name__, f' HTTP {status}' if status else '')
    if isinstance(exc, (AuthorizationRequired, RefreshError)):
        forget_credentials()
        return REAUTH
    if isinstance(exc, HttpError):
        status = getattr(getattr(exc, 'resp', None), 'status', None)
        if status == 401:
            forget_credentials()
            return REAUTH
        if status == 403:
            return 'Google ha denegado el acceso. Comprueba los permisos y las restricciones del centro.'
        if status == 404:
            return 'No existe esa clase o tarea, o no tienes acceso a ella.'
        if status == 429:
            return 'Google está limitando las peticiones. Espera un minuto y vuelve a intentarlo.'
        return f'Google Classroom ha devuelto un error HTTP {status}.'
    if isinstance(exc, TimeoutError):
        return 'Google tarda demasiado en responder. Inténtalo de nuevo en un momento.'
    return 'No se pudo completar la consulta. Comprueba la conexión e inténtalo de nuevo.'


def output(value):
    warning = token_warning() if isinstance(value, dict) else None
    if warning:
        value = {**value, 'aviso_token': warning}
    return json.dumps(value, ensure_ascii=False)


def tool_error(exc):
    return output({'error': safe_error(exc)})


# --- Memoria local (solo en ~/.classroom-mcp, nunca en Google) ----------------

TASK_STATES = {'ignorar': 'Ignorada por ti', 'hecha_fuera': 'Hecha fuera de Classroom',
               'en_progreso': 'En progreso', 'normal': None}
HIDDEN = {'ignorar', 'hecha_fuera'}


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def local_marks():
    return load_json(STATE_FILE, {}).get('tareas', {})


def mark_key(work):
    return f"{work.get('courseId')}/{work.get('id')}"


def annotate(item, marks):
    mark = marks.get(f"{item.get('id_clase')}/{item.get('id_tarea')}")
    if mark:
        item['tu_estado'] = TASK_STATES.get(mark.get('estado'), mark.get('estado'))
        if mark.get('nota'):
            item['tu_nota'] = mark['nota']
    return item


def hidden(work, marks):
    return marks.get(mark_key(work), {}).get('estado') in HIDDEN


def brief(work, submission, name, marks):
    """Versión mínima de una tarea para listados de un vistazo."""
    item = compact(work, submission, name)
    keep = ('clase', 'titulo', 'id_clase', 'id_tarea', 'entrega_legible', 'faltan', 'estado', 'nota', 'nota_maxima')
    return annotate({k: item[k] for k in keep if item.get(k) is not None}, marks)


def short_date(day):
    return f'{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}'


def keywords(*texts):
    words = set(re.findall(r'[a-z0-9]+', normalize(' '.join(filter(None, texts)))))
    return {w for w in words if len(w) >= 4 and w not in STOPWORDS and w not in GENERIC and not w.isdigit()}


def safe_fetch(fetch, service, course_id, what, errors):
    try:
        return fetch(service, course_id)
    except Exception as exc:
        message = safe_error(exc)
        if message == REAUTH:
            raise AuthorizationRequired(REAUTH)
        errors.append({'contenido': what, 'error': message})
        return []


# --- Herramientas MCP -------------------------------------------------------

@mcp.tool(annotations=READ_ONLY)
def listar_clases(incluir_archivadas: bool = False) -> str:
    """Clases en las que eres alumno: nombre, sección, aula, ID y enlace.

    Con incluir_archivadas=True añade las de cursos anteriores (marcadas con archivada=true);
    las demás herramientas también aceptan su nombre.
    """
    try:
        service = classroom()
        courses = all_courses(service) if incluir_archivadas else active_courses(service)
        return output([{'nombre': c.get('name', 'Sin nombre'), 'seccion': c.get('section'),
                        'aula': c.get('room'), 'id': c.get('id'), 'enlace': c.get('alternateLink'),
                        **({'archivada': True} if c.get('courseState') == 'ARCHIVED' else {})}
                       for c in courses])
    except Exception as exc:
        return tool_error(exc)


@mcp.tool(annotations=READ_ONLY)
def listar_tareas(clase: str, limite: int = 50) -> str:
    """Tareas de una clase (más recientes primero): plazo en hora de Madrid, días restantes, estado, nota, tema y enlace.

    `clase`: nombre (o parte, sin importar tildes) o ID. `limite` 1-200 (`total` dice cuántas hay).
    """
    if not 1 <= limite <= 200:
        return output({'error': 'limite debe estar entre 1 y 200.'})
    try:
        service = classroom()
        course = resolve_course(service, clase)
        topics = course_topics(service, course['id'])
        marks = local_marks()
        items = [annotate(add_topic(compact(w, s), w, topics), marks) for w, s in course_data(service, course['id'])]
        return output({'clase': course.get('name'), 'total': len(items), 'tareas': items[:limite]})
    except Exception as exc:
        return tool_error(exc)


def agenda_bucket(item):
    if item['vencida']:
        return 'vencidas'
    days = item['dias_restantes']
    if days is None:
        return 'sin_fecha'
    if days <= 0:
        return 'hoy'
    if days == 1:
        return 'manana'
    return 'proximos_7_dias' if days <= 7 else 'mas_adelante'


@mcp.tool(annotations=READ_ONLY)
def pendientes(dias: int = 0, clase: str = '') -> str:
    """Tareas sin entregar en todas las clases, ordenadas por plazo, con un resumen tipo agenda.

    Cada tarea trae `dias_restantes` (0 hoy, 1 mañana, negativo si ya pasó) y `entrega_legible`
    con el día de la semana: úsalos en vez de calcular fechas. `resumen` cuenta vencidas, hoy,
    mañana, próximos 7 días, más adelante y sin fecha. dias=0 incluye todas; si es positivo, solo
    las que vencen en los próximos `dias` días (y las vencidas); las sin fecha van en `sin_fecha`.
    `devueltas_sin_nota`: devueltas por el profesor sin calificar (puede que pida rehacerlas).
    `clase` vacía = todas; si no, nombre (o parte) o ID. `vencidas_hace_mas_de_30_dias` ayuda a
    separar lo urgente de lo que probablemente ya no cuenta. No incluye las que el alumno marcó
    como ignoradas o hechas fuera con marcar_tarea (`ocultas_por_ti` las cuenta).
    """
    if not 0 <= dias <= 365:
        return output({'error': 'El número de días debe estar entre 0 y 365.'})
    try:
        service = classroom()
        current = now()
        limit = current + timedelta(days=dias)
        pending, undated, review, returned = [], [], [], []
        marks, hidden_count = local_marks(), [0]

        def visit(name, data, _course):
            for work, submission in data:
                submission = submission or {}
                state = submission.get('state')
                if state in PENDING and hidden(work, marks):
                    hidden_count[0] += 1
                elif state in PENDING:
                    item = annotate(compact(work, submission, name), marks)
                    due = due_datetime(work)
                    if not dias:
                        pending.append(item)
                    elif due is None:
                        undated.append(item)
                    elif due <= limit:
                        pending.append(item)
                elif state == 'RETURNED' and submission.get('assignedGrade') is None and work.get('maxPoints'):
                    returned.append(compact(work, submission, name))
                elif state not in STATES:
                    review.append(compact(work, submission, name))

        courses = [resolve_course(service, clase)] if clase.strip() else active_courses(service)
        errors = collect(courses, visit)
        pending.sort(key=by_due)
        summary = dict.fromkeys(['vencidas', 'hoy', 'manana', 'proximos_7_dias', 'mas_adelante', 'sin_fecha'], 0)
        for item in pending + undated:
            summary[agenda_bucket(item)] += 1
        summary['vencidas_hace_mas_de_30_dias'] = sum(
            1 for item in pending if item['vencida'] and item['dias_restantes'] < -30)
        result = {'ahora_madrid': readable(current), 'resumen': {'total': len(pending) + len(undated), **summary},
                  'pendientes': pending}
        if dias:
            result['sin_fecha'] = sorted(undated, key=by_due)
        result.update(devueltas_sin_nota=sorted(returned, key=by_due), revisar_estado=review,
                      ocultas_por_ti=hidden_count[0], clases_no_consultadas=errors)
        return output(result)
    except Exception as exc:
        return tool_error(exc)


@mcp.tool(annotations=READ_ONLY)
def novedades(dias: int = 7, limite: int = 50) -> str:
    """Lo nuevo de los últimos `dias` días (1-60), del más reciente al más antiguo: tareas publicadas o
    modificadas, notas puestas o entregas devueltas por el profesor (tipo «nota» o «devuelta»),
    materiales y avisos. `limite` 1-200.
    """
    if not 1 <= dias <= 60 or not 1 <= limite <= 200:
        return output({'error': 'dias debe estar entre 1 y 60 y limite entre 1 y 200.'})
    try:
        service = classroom()
        courses = active_courses(service)
        since = now() - timedelta(days=dias)
        items, no_permission = [], []

        def visit_work(name, data, _course):
            for work, submission in data:
                when = changed_at(work)
                if when and when >= since:
                    items.append({'tipo': 'tarea', 'fecha_madrid': when.isoformat(timespec='minutes'),
                                  **compact(work, submission, name)})
                feedback = feedback_at(submission)
                if feedback and feedback >= since:
                    kind = 'nota' if (submission or {}).get('assignedGrade') is not None else 'devuelta'
                    items.append({'tipo': kind, 'fecha_madrid': feedback.isoformat(timespec='minutes'),
                                  **compact(work, submission, name)})

        def visitor(kind, formatter):
            def visit(name, data, _course):
                items.extend({'tipo': kind, **formatter(r, name)} for r in data if is_recent(r, since))
            return visit

        specs = [('tareas', course_data, visit_work)]
        for feature, kind, fetch, formatter in (
                ('avisos', 'aviso', course_announcements, compact_announcement),
                ('materiales', 'material', course_materials, compact_material)):
            if lacks(feature):
                no_permission.append(feature)
            else:
                specs.append((feature, fetch, visitor(kind, formatter)))
        errors = collect_all(courses, specs)
        items = newest_first(items)
        return output({'ahora_madrid': readable(now()), 'novedades': items[:limite], 'total': len(items),
                       'sin_permiso': no_permission, 'clases_no_consultadas': errors})
    except Exception as exc:
        return tool_error(exc)


@mcp.tool(annotations=READ_ONLY)
def buscar(texto: str, limite: int = 20) -> str:
    """Busca en tareas (título, enunciado, tema y nombres de adjuntos), materiales y avisos de todas las clases.

    Deben aparecer todas las palabras; ignora mayúsculas y tildes. `limite` (1-100) se aplica a cada tipo.
    """
    texto = texto.strip()
    if not normalize(texto).split() or not 1 <= limite <= 100:
        return output({'error': 'Indica un texto y un límite entre 1 y 100.'})
    try:
        service = classroom()
        courses = active_courses(service)
        works, notices, docs, no_permission = [], [], [], []

        def hit(resource, topics, *fields):
            return matches_words(texto, *fields, topics.get(resource.get('topicId')),
                                 *(m['titulo'] for m in materials(resource.get('materials'))))

        def visit_work(name, payload, _course):
            data, topics = payload
            works.extend(add_topic(compact(w, s, name), w, topics) for w, s in data
                         if hit(w, topics, w.get('title'), w.get('description')))

        def visit_notices(name, data, _course):
            notices.extend(compact_announcement(a, name) for a in data if hit(a, {}, a.get('text')))

        def visit_docs(name, payload, _course):
            data, topics = payload
            docs.extend(add_topic(compact_material(m, name), m, topics) for m in data
                        if hit(m, topics, m.get('title'), m.get('description')))

        specs = [('tareas', with_topics(course_data), visit_work)]
        kinds = [('avisos', course_announcements, visit_notices, notices),
                 ('materiales', with_topics(course_materials), visit_docs, docs)]
        for feature, fetch, visit, _found in kinds:
            if lacks(feature):
                no_permission.append(feature)
            else:
                specs.append((feature, fetch, visit))
        errors = collect_all(courses, specs)
        result = {'tareas': sorted(works, key=by_due)[:limite], 'total_tareas': len(works)}
        for feature, _fetch, _visit, found in kinds:
            if feature not in no_permission:
                result[feature] = newest_first(found)[:limite]
                result[f'total_{feature}'] = len(found)
        if lacks('temas'):
            no_permission.append('temas')
        result.update(sin_permiso=no_permission, clases_no_consultadas=errors)
        return output(result)
    except Exception as exc:
        return tool_error(exc)


@mcp.tool(annotations=READ_ONLY)
def detalle_tarea(clase: str = '', tarea: str = '') -> str:
    """Expediente completo de una tarea en una llamada: enunciado, plazo y tiempo restante, rúbrica con tu
    nivel, tu entrega y adjuntos, materiales del mismo tema, avisos del profesor que la mencionan y
    comentarios del profesor en tus archivos (si la lectura de Drive está activada).

    `clase`: nombre, parte, siglas, ID o URL. `tarea`: parte del título, ID o URL de Classroom (con la
    URL no hace falta `clase`). Para leer el contenido de los adjuntos usa leer_adjunto con su id_drive.
    """
    try:
        service = classroom()
        course = resolve_course(service, clase.strip() or parse_classroom_url(tarea)[0] or '')
        cid = course['id']
        work, submission = resolve_work(course_data(service, cid), tarea)
        submission = submission or {}
        topics = course_topics(service, cid)
        result = annotate(add_topic(compact(work, submission, course.get('name')), work, topics), local_marks())
        turned_in, returned = state_times(submission, 'TURNED_IN'), state_times(submission, 'RETURNED')
        teacher_files = materials(work.get('materials'))
        my_files = materials((submission.get('assignmentSubmission') or {}).get('attachments'))
        result.update({
            'tipo': WORK_TYPES.get(work.get('workType'), work.get('workType')),
            'categoria': (work.get('gradeCategory') or {}).get('name'),
            'enunciado': trim(work.get('description'), MAX_DESCRIPTION),
            'enunciado_truncado': is_truncated(work.get('description'), MAX_DESCRIPTION) or None,
            'materiales': teacher_files,
            'rubrica': rubric(service, work, submission),
            'publicada_madrid': parse_timestamp(work.get('creationTime')),
            'entregada_el_madrid': parse_timestamp(turned_in[-1]) if turned_in else None,
            'devuelta_el_madrid': parse_timestamp(returned[-1]) if returned else None,
            'opciones': (work.get('multipleChoiceQuestion') or {}).get('choices'),
            'adjuntos_entregados': my_files,
            'respuesta_corta': (submission.get('shortAnswerSubmission') or {}).get('answer'),
            'respuesta_test': (submission.get('multipleChoiceSubmission') or {}).get('answer'),
            'enlace_entrega': submission.get('alternateLink'),
        })
        problems = []
        if work.get('topicId') and not lacks('materiales'):
            same_topic = [m for m in safe_fetch(course_materials, service, cid, 'materiales', problems)
                          if m.get('topicId') == work['topicId']]
            result['materiales_del_tema'] = [{'titulo': m.get('title', 'Sin título'),
                                              'adjuntos': materials(m.get('materials'))} for m in same_topic][:10]
        if not lacks('avisos'):
            title = normalize(work.get('title', ''))
            words = keywords(work.get('title'), topics.get(work.get('topicId')))
            since = now() - timedelta(days=120)
            related = [a for a in safe_fetch(course_announcements, service, cid, 'avisos', problems)
                       if is_recent(a, since) and (title in normalize(a.get('text')) or
                                                   words & keywords(a.get('text')))]
            result['avisos_relacionados'] = [compact_announcement(a) for a in newest_first(
                [{**a, 'fecha_madrid': parse_timestamp(a.get('updateTime') or a.get('creationTime'))}
                 for a in related])][:5]
        readable_ids = [f for f in teacher_files + my_files if f.get('id_drive')]
        if readable_ids and lacks('drive'):
            result['lectura_de_adjuntos'] = ('Desactivada. Para que pueda leer los PDF y documentos, ejecuta '
                                             '«sh bin/classroom-mcp autorizar --drive».')
        elif my_files:
            comments = []
            for item in [f for f in my_files if f.get('id_drive')][:3]:
                try:
                    found = drive_comments(drive(), item['id_drive'])
                except Exception as exc:
                    log.info('Comentarios no disponibles: %s', type(exc).__name__)
                    continue
                if found:
                    comments.append({'archivo': item['titulo'], 'comentarios': found})
            result['comentarios_en_tu_entrega'] = comments
        if problems:
            result['no_consultado'] = problems
        return output({k: v for k, v in result.items() if v not in (None, [], '')})
    except Exception as exc:
        return tool_error(exc)


DRIVE_ID = re.compile(r'/d/([A-Za-z0-9_-]{15,})|[?&]id=([A-Za-z0-9_-]{15,})|^([A-Za-z0-9_-]{15,})$')
GOOGLE_EXPORTS = {
    'application/vnd.google-apps.document': ('text/markdown', 'Documento de Google'),
    'application/vnd.google-apps.presentation': ('text/plain', 'Presentación de Google'),
    'application/vnd.google-apps.spreadsheet': ('text/csv', 'Hoja de cálculo de Google (primera hoja)'),
    'application/vnd.google-apps.drawing': ('image/png', 'Dibujo de Google'),
}


def drive_id(value):
    match = DRIVE_ID.search((value or '').strip())
    if not match:
        raise UserError('Indica el id_drive del adjunto (lo dan detalle_tarea, materiales y avisos) o su enlace de Drive.')
    return next(group for group in match.groups() if group)


def drive_comments(service, file_id):
    """Comentarios en el margen de un archivo (lo que el profesor marcó en tu documento)."""
    response = service.comments().list(
        fileId=file_id, pageSize=100, includeDeleted=False,
        fields='comments(author(displayName),content,quotedFileContent(value),resolved,createdTime,'
               'replies(author(displayName),content))').execute(num_retries=RETRIES)
    return [{'autor': (c.get('author') or {}).get('displayName'),
             'comentario': trim(c.get('content'), 1000),
             'sobre_el_texto': trim((c.get('quotedFileContent') or {}).get('value'), 300) or None,
             'resuelto': bool(c.get('resolved')),
             'fecha_madrid': parse_timestamp(c.get('createdTime')),
             'respuestas': [{'autor': (r.get('author') or {}).get('displayName'), 'texto': trim(r.get('content'), 500)}
                            for r in c.get('replies', []) if r.get('content')]}
            for c in response.get('comments', [])][:50]


@mcp.tool(annotations=READ_ONLY, structured_output=False)
def leer_adjunto(adjunto: str, parte: int = 1, archivo_zip: str = '', comentarios: bool = False):
    """Lee el CONTENIDO real de un adjunto de Drive: PDF, Documentos/Presentaciones/Hojas de Google,
    Word, PowerPoint, Excel, notebooks, código o texto, y ZIP (sin `archivo_zip` lista su contenido;
    con él lee ese archivo). Las imágenes se devuelven como imagen para que puedas verlas.

    `adjunto`: el id_drive que dan detalle_tarea, materiales o avisos, o un enlace de Drive.
    El texto llega por partes de unos 8000 caracteres: `total_partes` dice cuántas hay y `parte`
    elige cuál. `comentarios=true` añade los comentarios del margen (p. ej. correcciones del
    profesor en tu documento). Requiere haber autorizado con «autorizar --drive».
    """
    try:
        require('drive')
        if parte < 1:
            raise UserError('`parte` empieza en 1.')
        file_id = drive_id(adjunto)
        service = drive()
        fields = 'id,name,mimeType,size,modifiedTime,webViewLink,shortcutDetails'
        meta = service.files().get(fileId=file_id, fields=fields, supportsAllDrives=True).execute(num_retries=RETRIES)
        if meta.get('mimeType') == 'application/vnd.google-apps.shortcut':  # acceso directo: se sigue
            file_id = (meta.get('shortcutDetails') or {}).get('targetId') or file_id
            meta = service.files().get(fileId=file_id, fields=fields, supportsAllDrives=True).execute(num_retries=RETRIES)
        name, mime = meta.get('name', 'archivo'), meta.get('mimeType', '')
        info = {'archivo': name, 'enlace': meta.get('webViewLink'), 'modificado_madrid': parse_timestamp(meta.get('modifiedTime'))}
        if mime in GOOGLE_EXPORTS:
            export_mime, info['tipo'] = GOOGLE_EXPORTS[mime]
            try:
                data = service.files().export(fileId=file_id, mimeType=export_mime).execute(num_retries=RETRIES)
            except HttpError:
                if export_mime != 'text/markdown':
                    raise
                data = service.files().export(fileId=file_id, mimeType='text/plain').execute(num_retries=RETRIES)
            if export_mime == 'image/png':
                return [output(info), Image(data=data, format='png')]
            blocks = lectores.text_blocks(data)
        elif mime.startswith('application/vnd.google-apps'):
            raise UserError(f'«{name}» es un elemento de Google que no se puede leer como archivo (formulario, carpeta...). Ábrelo con el enlace.')
        else:
            if int(meta.get('size') or 0) > MAX_DOWNLOAD:
                raise UserError(f'«{name}» pesa más de {MAX_DOWNLOAD // 2**20} MB: ábrelo con el enlace.')
            data = service.files().get_media(fileId=file_id, supportsAllDrives=True).execute(num_retries=RETRIES)
            info['tipo'] = mime or 'desconocido'
            if lectores.is_zip(name, mime):
                if not archivo_zip.strip():
                    entries = lectores.list_zip(data)
                    info.update(contenido_zip=entries[:300], total_archivos=len(entries),
                                siguiente='Usa archivo_zip con una ruta de la lista para leer ese archivo.')
                    return output(info)
                name = archivo_zip.strip()
                data = lectores.zip_member(data, name)
                info['archivo_dentro_del_zip'] = name
                mime = ''
            image_type = lectores.IMAGE_TYPES.get(mime) or lectores.IMAGE_TYPES.get(
                {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif',
                 '.webp': 'image/webp'}.get(Path(name.lower()).suffix, ''))
            if image_type:
                if len(data) > MAX_IMAGE:
                    raise UserError(f'La imagen «{name}» es demasiado grande para mostrarla: ábrela con el enlace.')
                return [output(info), Image(data=data, format=image_type)]
            blocks = lectores.extract(data, name, mime)
        parts = lectores.paginate(blocks)
        if parte > len(parts):
            raise UserError(f'Solo hay {len(parts)} parte(s).')
        chosen = parts[parte - 1]
        info.update(parte=parte, total_partes=len(parts), texto=chosen['texto'])
        if chosen['desde']:
            info['contiene'] = chosen['desde'] if chosen['desde'] == chosen['hasta'] else f"{chosen['desde']} a {chosen['hasta']}"
        if parte < len(parts):
            info['siguiente'] = f'Hay más: pide parte={parte + 1}.'
        if comentarios:
            info['comentarios'] = drive_comments(service, file_id)
        return output(info)
    except lectores.Unsupported as exc:
        return output({'error': str(exc)})
    except Exception as exc:
        return tool_error(exc)


@mcp.tool(annotations=READ_ONLY)
def hoy() -> str:
    """Parte del día en UNA llamada (úsala para «qué tengo hoy», «cómo voy» o «qué me toca»): fecha actual,
    entregas en las próximas 48 h con horas exactas, vencidas de la última semana, resto de la semana,
    devueltas sin nota, notas puestas en los últimos 7 días, entregas hechas sin adjunto, avisos de los
    últimos 3 días (marcando los importantes) y días de los próximos 14 en que se juntan varias entregas.
    """
    try:
        service = classroom()
        courses = active_courses(service)
        current, marks = now(), local_marks()
        urgent, overdue, week, returned, grades, empty, notices, load = [], [], [], [], [], [], [], {}

        def visit_work(name, data, _course):
            for work, submission in data:
                submission = submission or {}
                state, due = submission.get('state'), due_datetime(work)
                if state in PENDING and not hidden(work, marks):
                    item = brief(work, submission, name, marks)
                    if due and due >= current:
                        if (due - current).total_seconds() <= 48 * 3600:
                            urgent.append((due, item))
                        elif days_left(due) <= 7:
                            week.append((due, item))
                        if days_left(due) <= 14:
                            load.setdefault(due.date(), []).append(f'[{name}] {item["titulo"]}')
                    elif due and days_left(due) >= -7:
                        overdue.append((due, item))
                elif state == 'RETURNED' and submission.get('assignedGrade') is None and work.get('maxPoints'):
                    returned.append(brief(work, submission, name, marks))
                feedback = feedback_at(submission)
                if submission.get('assignedGrade') is not None and feedback and feedback >= current - timedelta(days=7):
                    grades.append({**brief(work, submission, name, marks), 'puesta_el': readable(feedback)})
                attachments = (submission.get('assignmentSubmission') or {}).get('attachments')
                if state == 'TURNED_IN' and work.get('workType', 'ASSIGNMENT') == 'ASSIGNMENT' and not attachments:
                    sent = state_times(submission, 'TURNED_IN')
                    sent_at = timestamp(sent[-1]) if sent else None
                    if sent_at is None or sent_at >= current - timedelta(days=30):
                        empty.append(brief(work, submission, name, marks))

        def visit_notices(name, data, _course):
            for notice in data:
                if is_recent(notice, current - timedelta(days=3)):
                    item = compact_announcement(notice, name)
                    item['importante'] = any(word in normalize(notice.get('text')) for word in URGENT_WORDS)
                    notices.append(item)

        specs, no_permission = [('tareas', course_data, visit_work)], []
        if lacks('avisos'):
            no_permission.append('avisos')
        else:
            specs.append(('avisos', course_announcements, visit_notices))
        errors = collect_all(courses, specs)
        ordered = lambda pairs, reverse=False: [item for _, item in sorted(pairs, key=lambda p: p[0], reverse=reverse)]
        return output({
            'ahora_madrid': readable(current),
            'urgente_48h': ordered(urgent),
            'vencidas_ultima_semana': ordered(overdue, reverse=True),
            'resto_de_la_semana': ordered(week),
            'devueltas_sin_nota': returned,
            'notas_ultimos_7_dias': grades,
            'entregadas_sin_adjunto': empty,
            'avisos_ultimos_3_dias': sorted(newest_first(notices), key=lambda n: not n['importante']),
            'dias_cargados': [{'dia': short_date(day), 'entregas': titles}
                              for day, titles in sorted(load.items()) if len(titles) >= 2],
            'sin_permiso': no_permission, 'clases_no_consultadas': errors})
    except Exception as exc:
        return tool_error(exc)


@mcp.tool(annotations=READ_ONLY)
def asignatura(clase: str) -> str:
    """Radiografía de una asignatura en una llamada, organizada por temas: para cada tema, sus tareas
    (estado, nota, plazo) y sus materiales (con id_drive para leer_adjunto). Arriba, el resumen:
    pendientes, vencidas, devueltas sin nota, pendientes de corregir, media estimada y últimos avisos.

    `clase`: nombre, parte, siglas, ID o URL de Classroom.
    """
    try:
        service = classroom()
        course = resolve_course(service, clase)
        cid, marks, problems = course['id'], local_marks(), []
        data = course_data(service, cid)
        topics = course_topics(service, cid)
        docs = [] if lacks('materiales') else safe_fetch(course_materials, service, cid, 'materiales', problems)
        notices = [] if lacks('avisos') else safe_fetch(course_announcements, service, cid, 'avisos', problems)
        groups = {name: {'tareas': [], 'materiales': []} for name in topics.values()}
        groups['Sin tema'] = {'tareas': [], 'materiales': []}
        pending = overdue = 0
        for work, submission in data:
            item = brief(work, submission, None, marks)
            item.pop('clase', None)
            item.pop('id_clase', None)
            groups.setdefault(topics.get(work.get('topicId'), 'Sin tema'), {'tareas': [], 'materiales': []})['tareas'].append(item)
            if (submission or {}).get('state') in PENDING and not hidden(work, marks):
                pending += 1
                due = due_datetime(work)
                overdue += bool(due and due < now())
        for doc in docs:
            groups.setdefault(topics.get(doc.get('topicId'), 'Sin tema'), {'tareas': [], 'materiales': []})['materiales'].append(
                {'titulo': doc.get('title', 'Sin título'), 'fecha_madrid': parse_timestamp(doc.get('creationTime')),
                 'adjuntos': materials(doc.get('materials'))})
        grades = grade_summary(course.get('name'), course, data)
        recent = [compact_announcement(a) for a in newest_first(
            [{**a, 'fecha_madrid': parse_timestamp(a.get('updateTime') or a.get('creationTime'))} for a in notices])][:5]
        result = {
            'clase': course.get('name'), 'ahora_madrid': readable(now()),
            'resumen': {'pendientes': pending, 'vencidas': overdue,
                        'devueltas_sin_nota': sum(1 for w, s in data if (s or {}).get('state') == 'RETURNED'
                                                  and (s or {}).get('assignedGrade') is None and w.get('maxPoints')),
                        'pendientes_de_corregir': grades['pendientes_de_corregir'],
                        'porcentaje_estimado': grades['porcentaje_estimado'], 'metodo_media': grades['metodo']},
            'avisos_recientes': recent,
            'temas': [{'tema': name, **group} for name, group in groups.items() if group['tareas'] or group['materiales']],
        }
        if lacks('temas'):
            result['sin_permiso'] = ['temas']
        if problems:
            result['no_consultado'] = problems
        return output(result)
    except Exception as exc:
        return tool_error(exc)


@mcp.tool(annotations=LOCAL_WRITE)
def marcar_tarea(clase: str, tarea: str, estado: str = 'ignorar', nota: str = '') -> str:
    """Guarda en el ordenador del alumno (nunca en Classroom) su estado personal de una tarea, para que lo
    recuerdes entre conversaciones: 'ignorar' (opcional o antigua: deja de salir en pendientes y hoy),
    'hecha_fuera' (entregada en papel o por otra vía), 'en_progreso' (con `nota`, p. ej. «me falta la
    captura de Wireshark») o 'normal' para quitar la marca.
    """
    try:
        key_state = normalize(estado).replace(' ', '_').replace('-', '_')
        if key_state not in TASK_STATES:
            raise UserError('estado debe ser ignorar, hecha_fuera, en_progreso o normal.')
        service = classroom()
        course = resolve_course(service, clase.strip() or parse_classroom_url(tarea)[0] or '')
        work, _ = resolve_work(course_data(service, course['id']), tarea)
        state = load_json(STATE_FILE, {})
        tasks = state.setdefault('tareas', {})
        if key_state == 'normal':
            tasks.pop(mark_key(work), None)
        else:
            tasks[mark_key(work)] = {'estado': key_state, 'nota': trim(nota, 500), 'titulo': work.get('title'),
                                     'clase': course.get('name'), 'fecha': now().isoformat(timespec='minutes')}
        atomic_write(STATE_FILE, json.dumps(state, ensure_ascii=False, indent=1))
        return output({'ok': True, 'clase': course.get('name'), 'tarea': work.get('title'),
                       'estado': TASK_STATES[key_state] or 'Sin marca', 'nota': trim(nota, 500) or None})
    except Exception as exc:
        return tool_error(exc)


def fingerprint(work, submission, course_name):
    submission = submission or {}
    return {'c': course_name, 't': work.get('title', ''), 'd': due_date(work),
            'h': hashlib.sha256((work.get('description') or '').encode()).hexdigest()[:16],
            'm': sorted(m['titulo'] for m in materials(work.get('materials'))),
            'g': submission.get('assignedGrade'), 's': submission.get('state')}


def human_due(value):
    return readable(datetime.fromisoformat(value)) if value else 'sin fecha'


@mcp.tool(annotations=READ_ONLY)
def cambios() -> str:
    """Qué ha cambiado desde la última vez que se consultó (memoria local): tareas nuevas o retiradas,
    plazos movidos, enunciados editados, adjuntos cambiados, notas nuevas o cambiadas, entregas
    devueltas, avisos nuevos y materiales nuevos o cambiados. La primera vez solo guarda la referencia.
    """
    try:
        service = classroom()
        courses = active_courses(service)
        old = load_json(SNAPSHOT_FILE, {})
        new = {'fecha': now().isoformat(timespec='minutes'), 'clases': [], 'tareas': {}, 'avisos': {}, 'materiales': {}}
        ok_courses = set()

        def visit_work(name, data, course):
            ok_courses.add(course['id'])
            for work, submission in data:
                new['tareas'][f"{course['id']}/{work.get('id')}"] = fingerprint(work, submission, name)

        def visit_notices(name, data, course):
            for notice in data:
                new['avisos'][f"{course['id']}/{notice.get('id')}"] = {'c': name, 'x': trim(notice.get('text'), 300),
                                                                      'f': parse_timestamp(notice.get('creationTime'))}

        def visit_docs(name, data, course):
            for doc in data:
                new['materiales'][f"{course['id']}/{doc.get('id')}"] = {
                    'c': name, 't': doc.get('title', ''), 'm': sorted(m['titulo'] for m in materials(doc.get('materials')))}

        specs, no_permission = [('tareas', course_data, visit_work)], []
        for feature, fetch, visit in (('avisos', course_announcements, visit_notices),
                                      ('materiales', course_materials, visit_docs)):
            if lacks(feature):
                no_permission.append(feature)
            else:
                specs.append((feature, fetch, visit))
        errors = collect_all(courses, specs)
        # Las clases que han fallado conservan su referencia anterior (no se dan por vacías).
        for section in ('tareas', 'avisos', 'materiales'):
            for key, value in old.get(section, {}).items():
                if key.split('/')[0] not in ok_courses:
                    new[section].setdefault(key, value)
        new['clases'] = sorted(ok_courses | {c for c in old.get('clases', []) if c not in ok_courses})
        atomic_write(SNAPSHOT_FILE, json.dumps(new, ensure_ascii=False))
        if not old:
            return output({'primera_vez': True, 'mensaje': 'Referencia guardada. A partir de ahora cambios dirá qué '
                           'se ha movido desde esta consulta.', 'clases_no_consultadas': errors})
        known = set(old.get('clases', []))
        found = []
        for key, now_fp in new['tareas'].items():
            cid = key.split('/')[0]
            before = old.get('tareas', {}).get(key)
            base = {'clase': now_fp['c'], 'titulo': now_fp['t'], 'id_clase': cid, 'id_tarea': key.split('/')[1]}
            if cid not in ok_courses:
                continue
            if before is None:
                if cid in known:
                    found.append({'tipo': 'tarea_nueva', **base, 'detalle': f"entrega: {human_due(now_fp['d'])}"})
                continue
            if before.get('d') != now_fp['d']:
                found.append({'tipo': 'plazo_cambiado', **base, 'detalle': f"{human_due(before.get('d'))} → {human_due(now_fp['d'])}"})
            if before.get('h') != now_fp['h']:
                found.append({'tipo': 'enunciado_editado', **base})
            if before.get('m') != now_fp['m']:
                added, removed = sorted(set(now_fp['m']) - set(before.get('m', []))), sorted(set(before.get('m', [])) - set(now_fp['m']))
                found.append({'tipo': 'adjuntos_cambiados', **base, 'detalle': {'añadidos': added, 'quitados': removed}})
            if before.get('g') != now_fp['g'] and now_fp['g'] is not None:
                kind = 'nota_nueva' if before.get('g') is None else 'nota_cambiada'
                found.append({'tipo': kind, **base, 'detalle': f"{before.get('g')} → {now_fp['g']}" if before.get('g') is not None else now_fp['g']})
            if before.get('s') != now_fp['s'] and now_fp['s'] == 'RETURNED':
                found.append({'tipo': 'devuelta', **base})
        for key, before in old.get('tareas', {}).items():
            if key.split('/')[0] in ok_courses and key not in new['tareas']:
                found.append({'tipo': 'tarea_retirada', 'clase': before.get('c'), 'titulo': before.get('t')})
        for key, notice in new['avisos'].items():
            if key not in old.get('avisos', {}) and key.split('/')[0] in known and 'avisos' not in no_permission and old.get('avisos'):
                found.append({'tipo': 'aviso_nuevo', 'clase': notice['c'], 'detalle': notice['x'], 'fecha_madrid': notice['f']})
        for key, doc in new['materiales'].items():
            before = old.get('materiales', {}).get(key)
            if key.split('/')[0] not in known or not old.get('materiales'):
                continue
            if before is None:
                found.append({'tipo': 'material_nuevo', 'clase': doc['c'], 'titulo': doc['t']})
            elif before.get('m') != doc['m'] or before.get('t') != doc['t']:
                found.append({'tipo': 'material_cambiado', 'clase': doc['c'], 'titulo': doc['t']})
        for cid in ok_courses - known:
            name = next((c.get('name') for c in courses if c.get('id') == cid), cid)
            found.append({'tipo': 'clase_nueva', 'clase': name})
        return output({'desde': human_due(old.get('fecha')), 'ahora_madrid': readable(now()), 'cambios': found,
                       'total': len(found), 'sin_permiso': no_permission, 'clases_no_consultadas': errors})
    except Exception as exc:
        return tool_error(exc)


@mcp.prompt()
def plan_semanal() -> str:
    """Plan de estudio de la semana a partir de tus entregas reales."""
    return ('Llama a hoy y a pendientes(dias=7). Con esos datos (sin inventar fechas), hazme un plan para los '
            'próximos 7 días: primero lo urgente y lo vencido recuperable, reparte el resto por días evitando '
            'los días cargados, estima el esfuerzo de cada tarea y dime qué puedo quitarme hoy en 30 minutos.')


@mcp.prompt()
def preparar_examen(clase: str, tema: str) -> str:
    """Guía de repaso y simulacro de examen con el material real del profesor."""
    return (f'Voy a preparar el examen de «{tema}» de {clase}. Llama a asignatura("{clase}") y a buscar("{tema}"); '
            'revisa los avisos que hablen del examen. Lee con leer_adjunto los materiales de ese tema (todas las '
            'partes necesarias) y mis prácticas corregidas de ese tema con su rúbrica. Después: resumen de lo que '
            'entra, mis puntos débiles según las notas y rúbricas, y un simulacro de 10 preguntas al estilo del '
            'profesor, con soluciones al final. Cita de qué archivo sale cada cosa.')


@mcp.prompt()
def revisar_entrega(clase: str, tarea: str) -> str:
    """Revisión de una entrega contra el enunciado y la rúbrica."""
    return (f'Llama a detalle_tarea("{clase}", "{tarea}"). Lee con leer_adjunto el enunciado adjunto del profesor y '
            'mis archivos entregados (con comentarios=true). Compara criterio por criterio con la rúbrica y el '
            'enunciado: qué cumplo, qué falta, qué mejorar para la nota máxima, y requisitos de formato o nombre '
            'de archivo que no cumpla. Si ya está corregida, explícame dónde perdí puntos.')


@mcp.tool(annotations=READ_ONLY)
def avisos(clase: str = '', dias: int = 30, limite: int = 20) -> str:
    """Avisos del profesor en el tablón (exámenes, cambios de fecha...), del más reciente al más antiguo.

    `clase` vacía = todas las clases; si no, nombre (o parte) o ID. `dias` 1-365, `limite` 1-100.
    """
    if not 1 <= dias <= 365 or not 1 <= limite <= 100:
        return output({'error': 'dias debe estar entre 1 y 365 y limite entre 1 y 100.'})
    try:
        require('avisos')
        service = classroom()
        courses = [resolve_course(service, clase)] if clase.strip() else active_courses(service)
        since = now() - timedelta(days=dias)
        found = []

        def visit(name, data, _course):
            found.extend(compact_announcement(a, name) for a in data if is_recent(a, since))

        errors = collect(courses, visit, course_announcements)
        found = newest_first(found)
        return output({'avisos': found[:limite], 'total': len(found), 'clases_no_consultadas': errors})
    except Exception as exc:
        return tool_error(exc)


@mcp.tool(annotations=READ_ONLY)
def materiales(clase: str, limite: int = 50) -> str:
    """Material de clase publicado por el profesor (temario, apuntes, enlaces) con su tema, del más reciente al más antiguo.

    `clase`: nombre (o parte) o ID. `limite` 1-200 (`total` dice cuántos hay).
    """
    if not 1 <= limite <= 200:
        return output({'error': 'limite debe estar entre 1 y 200.'})
    try:
        require('materiales')
        service = classroom()
        course = resolve_course(service, clase)
        topics = course_topics(service, course['id'])
        items = [add_topic(compact_material(m), m, topics) for m in course_materials(service, course['id'])]
        return output({'clase': course.get('name'), 'total': len(items), 'materiales': newest_first(items)[:limite]})
    except Exception as exc:
        return tool_error(exc)


def grade_summary(name, course, data):
    """Notas de una clase y media estimada con el mismo método que tenga configurado Classroom."""
    graded = [(w, s) for w, s in data if (s or {}).get('assignedGrade') is not None]
    scored = [(w, s) for w, s in graded if w.get('maxPoints')]
    got = sum(s['assignedGrade'] for _, s in scored)
    total = sum(w['maxPoints'] for w, _ in scored)
    items = []
    for work, submission in graded:
        item = compact(work, submission)
        for key in ('id_clase', 'vencida', 'dias_restantes', 'entrega_legible'):
            item.pop(key, None)
        if (work.get('gradeCategory') or {}).get('name'):
            item['categoria'] = work['gradeCategory']['name']
        items.append(item)
    result = {'clase': name, 'tareas_calificadas': len(graded),
              'pendientes_de_corregir': sum(1 for _, s in data if (s or {}).get('state') == 'TURNED_IN'
                                            and s.get('assignedGrade') is None),
              'puntos': round(got, 2), 'puntos_maximos': round(total, 2)}
    settings = (course or {}).get('gradebookSettings') or {}
    categories = {c.get('id'): c for c in settings.get('gradeCategories', []) if c.get('id')}
    if settings.get('calculationType') == 'WEIGHTED_CATEGORIES' and categories:
        per = {}
        for work, submission in scored:
            cid = (work.get('gradeCategory') or {}).get('id')
            if cid in categories:
                g, m = per.get(cid, (0, 0))
                per[cid] = (g + submission['assignedGrade'], m + work['maxPoints'])
        weight = sum(categories[c].get('weight', 0) for c in per)
        result['metodo'] = ('categorías ponderadas según Classroom; el peso de las categorías '
                            'sin notas se reparte entre las demás')
        result['porcentaje_estimado'] = (round(100 * sum(categories[c].get('weight', 0) * g / m
                                                         for c, (g, m) in per.items()) / weight, 1)
                                         if weight else None)
        result['categorias'] = sorted(
            ({'categoria': categories[c].get('name'), 'peso_pct': categories[c].get('weight', 0) / 10000,
              'porcentaje': round(100 * g / m, 1)} for c, (g, m) in per.items()),
            key=lambda c: c['categoria'] or '')
        uncategorized = sum(1 for w, _ in scored if (w.get('gradeCategory') or {}).get('id') not in categories)
        if uncategorized:
            result['sin_categoria_excluidas'] = uncategorized
    else:
        result['metodo'] = 'puntos totales (suma de puntos obtenidos entre puntos posibles)'
        result['porcentaje_estimado'] = round(100 * got / total, 1) if total else None
    result['notas'] = sorted(items, key=by_due)
    return result


@mcp.tool(annotations=READ_ONLY)
def notas(clase: str = '') -> str:
    """Notas publicadas por el profesor, por clase, con una media estimada.

    `clase` vacía = todas; si no, nombre (o parte) o ID. `porcentaje_estimado` usa el método que el
    profesor haya configurado en Classroom (puntos totales o categorías ponderadas, ver `metodo`).
    Es una estimación: no incluye notas sin publicar ni ajustes manuales del profesor.
    """
    try:
        service = classroom()
        courses = [resolve_course(service, clase)] if clase.strip() else active_courses(service)
        classes = []
        errors = collect(courses, lambda name, data, course: classes.append(grade_summary(name, course, data)))
        classes.sort(key=lambda c: c['clase'])
        return output({'clases': classes, 'clases_no_consultadas': errors})
    except Exception as exc:
        return tool_error(exc)


# --- Autorización OAuth -----------------------------------------------------

def authorize(with_drive=False):
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Se conserva la lectura de Drive si ya estaba autorizada, para no perderla al renovar.
    with_drive = with_drive or DRIVE_SCOPE in (read_token_file().get('scopes') or [])
    scopes = SCOPES + ([DRIVE_SCOPE] if with_drive else [])
    optional_groups = {k: v for k, v in OPTIONAL.items() if k != 'drive' or with_drive}
    if not CLIENT.is_file():
        raise SystemExit(f'Falta {CLIENT}. Descarga el JSON OAuth de tipo «Escritorio» '
                         'desde Google Cloud y guárdalo con ese nombre.')
    # Mecanismo oficial de oauthlib para aceptar la vuelta por http://localhost. Solo afecta a
    # este proceso (el comando «autorizar»), que escucha únicamente en 127.0.0.1.
    os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'

    def new_flow():
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT), scopes, autogenerate_code_verifier=True)
        flow.redirect_uri = f'http://localhost:{AUTH_PORT}/callback'
        return flow

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # La URL de vuelta contiene un código temporal: no se registra.

        def reply(self, message):
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(message.encode('utf-8'))
            print(message, flush=True)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == '/':
                # Flujo nuevo en cada intento: state y PKCE nuevos tras un fallo o una cancelación.
                self.server.flow = new_flow()
                auth_url, _ = self.server.flow.authorization_url(prompt='consent')
                self.send_response(302)
                self.send_header('Location', auth_url)
                self.end_headers()
                return
            if path != '/callback':
                self.send_error(404)
                return
            if 'error' in parse_qs(urlparse(self.path).query):
                self.reply('Has cancelado la autorización o Google la ha rechazado. '
                           f'Para reintentar abre http://localhost:{AUTH_PORT}')
                return
            flow = self.server.flow
            if flow is None:
                self.reply(f'Empieza abriendo http://localhost:{AUTH_PORT}')
                return
            try:
                flow.fetch_token(authorization_response=f'http://localhost:{AUTH_PORT}{self.path}')
            except Exception:
                self.reply('No se pudo completar la autorización (¿caducada?). '
                           f'Vuelve a abrir http://localhost:{AUTH_PORT}')
                return
            creds = flow.credentials
            granted = creds.granted_scopes or creds.scopes or []
            if isinstance(granted, str):
                granted = granted.split()
            missing = missing_permissions(granted)
            if missing:
                self.reply('Faltan permisos imprescindibles: ' + ', '.join(missing) + '. Marca todas '
                           f'las casillas en la pantalla de Google. Vuelve a abrir http://localhost:{AUTH_PORT}')
                return
            if not creds.refresh_token:
                self.reply('Google no ha devuelto un token de renovación. Revoca el acceso en '
                           'myaccount.google.com/permissions y vuelve a intentarlo.')
                return
            write_token(creds, granted, authorized_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
            self.server.completed = True
            optional = missing_permissions(granted, optional_groups)
            self.reply('Autorización guardada. Ya puedes cerrar esta pestaña.' + (
                f' Aviso: sin permiso de {", ".join(optional)}; esas funciones quedan desactivadas.'
                if optional else ''))

    try:
        httpd = HTTPServer(('127.0.0.1', AUTH_PORT), Handler)
    except OSError:
        raise SystemExit(f'El puerto {AUTH_PORT} está ocupado. Cierra la autorización anterior y vuelve a intentarlo.')
    httpd.completed = False
    httpd.flow = None
    httpd.timeout = 5
    deadline = time.monotonic() + 600
    print(f'Abre http://localhost:{AUTH_PORT} en Chrome con el perfil del instituto (10 minutos).', flush=True)
    try:
        while not httpd.completed:
            if time.monotonic() > deadline:
                raise SystemExit('Tiempo agotado. Vuelve a ejecutar: sh bin/classroom-mcp autorizar')
            httpd.handle_request()
    except KeyboardInterrupt:
        raise SystemExit('\nAutorización cancelada.')
    finally:
        httpd.server_close()


def disconnect():
    """Revoca el acceso en Google (si se puede) y borra el token local."""
    if not TOKEN.is_file():
        print('No hay ninguna autorización guardada.')
        return
    try:
        data = json.loads(TOKEN.read_text(encoding='utf-8'))
        token = data.get('refresh_token') or data.get('token')
    except (ValueError, OSError):
        token = None
    revoked = False
    if token:
        try:
            import requests
            response = requests.post('https://oauth2.googleapis.com/revoke', data={'token': token}, timeout=10)
            revoked = response.status_code == 200
        except Exception:
            pass
    TOKEN.unlink()
    forget_credentials()
    print('Token local borrado. ' + ('Acceso revocado en Google.' if revoked else
          'No se pudo revocar en Google: hazlo en https://myaccount.google.com/permissions'))


# --- Diagnóstico ------------------------------------------------------------

def check():
    """Prueba real de token y API. Imprime solo recuentos, nunca tokens."""
    print(f'Carpeta de datos: {DATA}')
    print(f'  credentials.json: {"sí" if CLIENT.is_file() else "no"}   token.json: {"sí" if TOKEN.is_file() else "no"}')
    if TOKEN.is_file() and TOKEN.stat().st_mode & 0o077:
        print('  AVISO: token.json es legible por otros usuarios. Ejecuta: chmod 600', TOKEN)
    try:
        creds = credentials()
    except AuthorizationRequired:
        raise SystemExit(REAUTH)
    age = token_age()
    if age is not None:
        print(f'Autorizado hace {age.days} días y {age.seconds // 3600} h. Si la app OAuth está en modo '
              'Pruebas, Google la invalida a los 7 días.')
    stored = creds.scopes or []
    print('Permisos guardados:', ', '.join(s.replace(_G, '') for s in stored) or '(no constan)')
    optional = missing_permissions(stored, {k: v for k, v in OPTIONAL.items() if k != 'drive'}) if stored else []
    print('Lectura de adjuntos (Drive):', 'activada' if stored and DRIVE_SCOPE in stored else
          'desactivada (para activarla: sh bin/classroom-mcp autorizar --drive)')
    if optional:
        print(f'  Sin permiso de {", ".join(optional)}: vuelve a ejecutar «autorizar» para activarlos.')
    try:
        courses = active_courses(classroom(creds))
    except Exception as exc:
        raise SystemExit('Fallo al listar clases: ' + safe_error(exc))
    print(f'Clases activas como alumno: {len(courses)}')
    totals = {'tareas': 0, 'sin_entrega': 0, 'pendientes': 0}
    for course, data, exc in gather(courses):
        if exc is not None:
            print(f'  ✗ {course.get("name", "Sin nombre")}: {safe_error(exc)}')
            continue
        totals['tareas'] += len(data)
        totals['sin_entrega'] += sum(1 for _, s in data if s is None)
        totals['pendientes'] += sum(1 for _, s in data if (s or {}).get('state') in PENDING)
    print(f'Tareas: {totals["tareas"]}  pendientes: {totals["pendientes"]}  '
          f'sin registro de entrega: {totals["sin_entrega"]}')
    for feature, fetch in (('avisos', course_announcements), ('materiales', course_materials)):
        if feature in optional:
            continue
        results = gather(courses, fetch)
        failed = [c.get('name', 'Sin nombre') for c, _, exc in results if exc is not None]
        count = sum(len(data) for _, data, exc in results if exc is None)
        print(f'{feature.capitalize()}: {count}' + (f'  (fallan: {", ".join(failed)})' if failed else ''))
    print('OK' if totals['tareas'] or not courses else 'Ninguna tarea visible: revisa los permisos.')


# --- Calendario .ics -----------------------------------------------------------

def ics_text(value):
    return (value or '').replace('\\', '\\\\').replace(';', '\\;').replace(',', '\\,').replace('\n', '\\n')


def ics_fold(line):
    """RFC 5545: líneas de 75 octetos como máximo, sin partir caracteres UTF-8."""
    parts, current = [], ''
    for char in line:
        if len((current + char).encode('utf-8')) > 75:
            parts.append(current)
            current = ' ' + char
        else:
            current += char
    parts.append(current)
    return '\r\n'.join(parts)


def ics_time(value):
    return value.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def calendar_feed(days_back=30):
    """Calendario con las entregas desde hace `days_back` días. Las pendientes llevan aviso el día antes."""
    courses = active_courses(classroom())
    since = now() - timedelta(days=days_back)
    stamp = ics_time(now())
    lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Classroom MCP//ES', 'CALSCALE:GREGORIAN',
             'METHOD:PUBLISH', 'X-WR-CALNAME:Entregas de Classroom', 'X-WR-TIMEZONE:Europe/Madrid',
             'REFRESH-INTERVAL;VALUE=DURATION:PT2H', 'X-PUBLISHED-TTL:PT2H']

    def visit(name, data, _course):
        for work, submission in data:
            due = due_datetime(work)
            if not due or due < since:
                continue
            submission = submission or {}
            state = submission.get('state')
            pending = state in PENDING
            details = [f'Estado: {STATES.get(state, "desconocido")}']
            if submission.get('assignedGrade') is not None:
                points = f'/{work["maxPoints"]}' if work.get('maxPoints') else ''
                details.append(f'Nota: {submission["assignedGrade"]}{points}')
            if work.get('alternateLink'):
                details.append(work['alternateLink'])
            title = work.get('title', 'Sin título')
            lines.extend([
                'BEGIN:VEVENT', f'UID:{work.get("courseId")}-{work.get("id")}@classroom-mcp', f'DTSTAMP:{stamp}',
                f'DTSTART:{ics_time(due - timedelta(minutes=30))}', f'DTEND:{ics_time(due)}',
                'SUMMARY:' + ics_text(f'{"Entregar" if pending else "✓"} [{name}] {title}'),
                'DESCRIPTION:' + ics_text('\n'.join(details))])
            if work.get('alternateLink'):
                lines.append('URL:' + work['alternateLink'])
            if pending:
                lines.extend(['BEGIN:VALARM', 'ACTION:DISPLAY', 'TRIGGER:-P1D',
                              'DESCRIPTION:' + ics_text(f'Mañana vence: {title}'), 'END:VALARM'])
            lines.append('END:VEVENT')

    collect(courses, visit)
    lines.append('END:VCALENDAR')
    return '\r\n'.join(ics_fold(line) for line in lines) + '\r\n'


def export_calendar(path):
    try:
        content = calendar_feed()
    except Exception as exc:
        raise SystemExit(safe_error(exc))
    Path(path).write_text(content, encoding='utf-8', newline='')
    print(f'Calendario guardado en {path}. Impórtalo en Calendario de Apple o Google Calendar.')


def with_calendar(app):
    """Sirve GET /calendario.ics (ya autenticado por require_secret) para suscribirse desde un calendario."""
    async def wrapped(scope, receive, send):
        if scope['type'] == 'http' and scope.get('path') == '/calendario.ics':
            import anyio
            try:
                status, body, kind = 200, (await anyio.to_thread.run_sync(calendar_feed)).encode(), b'text/calendar; charset=utf-8'
            except Exception as exc:
                status, body, kind = 503, safe_error(exc).encode(), b'text/plain; charset=utf-8'
            await send({'type': 'http.response.start', 'status': status,
                        'headers': [(b'content-type', kind), (b'cache-control', b'no-store')]})
            await send({'type': 'http.response.body', 'body': b'' if scope.get('method') == 'HEAD' else body})
            return
        await app(scope, receive, send)
    return wrapped


# --- Transporte HTTP ---------------------------------------------------------

def require_secret(app, secret):
    """Middleware ASGI: exige `Authorization: Bearer <secreto>` o la ruta /<secreto>/mcp.

    La ruta secreta existe para clientes que no permiten cabeceras propias (p. ej. ChatGPT
    sin OAuth). Cualquier otra petición HTTP recibe 401 antes de llegar al MCP.
    """
    secret_b = secret.encode()

    def bearer_ok(header):
        scheme, _, token = header.partition(b' ')
        # Se compara siempre (aunque el esquema no sea Bearer) para no dar pistas por tiempo.
        return hmac.compare_digest(token.strip(), secret_b) and scheme.lower() == b'bearer'

    async def wrapped(scope, receive, send):
        if scope['type'] == 'websocket':  # el MCP no usa websockets
            await send({'type': 'websocket.close', 'code': 1008})
            return
        if scope['type'] == 'http' and scope.get('path') == '/healthz':  # sin datos: para monitores
            await send({'type': 'http.response.start', 'status': 200,
                        'headers': [(b'content-type', b'text/plain')]})
            await send({'type': 'http.response.body', 'body': b'ok'})
            return
        if scope['type'] == 'http':
            path = scope.get('path', '')
            parts = path.split('/', 2)  # ['', primer_segmento, resto]
            headers = dict(scope.get('headers') or [])
            if len(parts) > 1 and hmac.compare_digest(parts[1].encode(), secret_b):
                rest = '/' + (parts[2] if len(parts) > 2 else '')
                scope = {**scope, 'path': rest, 'raw_path': rest.encode()}
            elif not bearer_ok(headers.get(b'authorization', b'')):
                await send({'type': 'http.response.start', 'status': 401,
                            'headers': [(b'content-type', b'application/json'),
                                        (b'www-authenticate', b'Bearer')]})
                await send({'type': 'http.response.body', 'body': b'{"error":"no autorizado"}'})
                return
        await app(scope, receive, send)
    return wrapped


def public_host(value):
    """Acepta «dominio», «https://dominio/» o «dominio:puerto» y devuelve «dominio[:puerto]»."""
    value = (value or '').strip()
    if not value:
        return ''
    netloc = urlparse(value if '//' in value else '//' + value).netloc.lower()
    if not netloc or '@' in netloc:
        raise SystemExit(f'CLASSROOM_MCP_PUBLIC_HOST no es un dominio válido: {value!r}')
    return netloc


def serve_http():
    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    secret = os.environ.get('CLASSROOM_MCP_TOKEN', '')
    if len(secret) < 32 or '/' in secret:
        raise SystemExit('Define CLASSROOM_MCP_TOKEN (32+ caracteres, sin «/»). Genera uno con:\n'
                         '  python3 -c "import secrets; print(secrets.token_urlsafe(32))"')
    host = os.environ.get('CLASSROOM_MCP_HOST', '127.0.0.1')
    port = env_int('CLASSROOM_MCP_PORT', 8000)
    if host not in ('127.0.0.1', 'localhost', '::1'):
        print(f'AVISO: escuchando en {host}. Sin HTTPS delante (Caddy) el secreto viaja en claro.',
              file=sys.stderr, flush=True)
    public = public_host(os.environ.get('CLASSROOM_MCP_PUBLIC_HOST'))
    hosts = ['127.0.0.1:*', 'localhost:*', '[::1]:*']
    origins = ['http://127.0.0.1:*', 'http://localhost:*', 'http://[::1]:*']
    if public:
        hosts += [public, f'{public}:*']
        origins += [f'https://{public}']
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins)
    mcp.settings.stateless_http = True  # sobrevive a reinicios y no depende de sesiones
    credentials()  # falla al arrancar si no hay token válido, no en la primera consulta
    print(f'MCP HTTP en http://{host}:{port}/mcp (cabecera Bearer) o /<token>/mcp; '
          'calendario en /<token>/calendario.ics', flush=True)
    # access_log=False: la ruta puede contener el secreto.
    uvicorn.run(require_secret(with_calendar(mcp.streamable_http_app()), secret), host=host, port=port,
                log_level='warning', access_log=False, proxy_headers=True)


if __name__ == '__main__':
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    if command == 'autorizar':
        authorize(with_drive='--drive' in sys.argv[2:])
    elif command == 'comprobar':
        check()
    elif command == 'desconectar':
        disconnect()
    elif command == 'tono':
        choice = (sys.argv[2] if len(sys.argv) > 2 else '').strip().lower()
        if choice not in ('normal',) + TONE_NAMES:
            raise SystemExit('Uso: sh bin/classroom-mcp tono normal|sarcastico')
        DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(DATA / 'ajustes.json', json.dumps({'tono': 'sarcastico' if choice in TONE_NAMES else 'normal'}))
        print(f'Tono «{choice}» guardado. Reinicia tus clientes (ChatGPT, Claude...) para que lo apliquen.')
    elif command == 'calendario':
        export_calendar(sys.argv[2] if len(sys.argv) > 2 else 'entregas.ics')
    elif command == 'http':
        try:
            serve_http()
        except AuthorizationRequired:
            raise SystemExit(REAUTH)
    elif command:
        raise SystemExit(__doc__)
    else:
        mcp.run(transport='stdio')
