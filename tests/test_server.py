"""Pruebas aisladas: simulan Google y MCP, así que no necesitan red, token ni dependencias.

Ejecutar desde la raíz del proyecto:  python3 tests/test_server.py
"""
import asyncio
import base64
import io
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

STUBS = ['google', 'google.auth', 'google.auth.exceptions', 'google.auth.transport',
         'google.auth.transport.requests', 'google.oauth2', 'google.oauth2.credentials',
         'google_auth_oauthlib', 'google_auth_oauthlib.flow', 'googleapiclient',
         'googleapiclient.discovery', 'googleapiclient.errors', 'mcp', 'mcp.server',
         'mcp.server.fastmcp', 'mcp.types', 'google_auth_httplib2', 'httplib2']
for name in STUBS:
    sys.modules[name] = types.ModuleType(name)


class RefreshError(Exception):
    pass


class HttpError(Exception):
    def __init__(self, status):
        super().__init__(f'detalle interno {status}')
        self.resp = types.SimpleNamespace(status=status)


class FastMCP:
    def __init__(self, *args, **kwargs):
        pass

    def tool(self, **kwargs):
        return lambda f: f

    def prompt(self, **kwargs):
        return lambda f: f


class Image:
    def __init__(self, data=None, format=None):
        self.data, self.format = data, format


sys.modules['google.auth.exceptions'].RefreshError = RefreshError
sys.modules['google.auth.transport.requests'].Request = object
sys.modules['google.oauth2.credentials'].Credentials = object
sys.modules['google_auth_oauthlib.flow'].InstalledAppFlow = object
sys.modules['googleapiclient.discovery'].build = lambda *a, **k: None
sys.modules['googleapiclient.errors'].HttpError = HttpError
sys.modules['mcp.server.fastmcp'].FastMCP = FastMCP
sys.modules['mcp.server.fastmcp'].Image = Image
sys.modules['mcp.types'].ToolAnnotations = lambda **k: k

import logging
logging.getLogger('classroom_mcp').setLevel(logging.ERROR)  # los avisos de fallos esperados ensucian la salida

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # para «import lectores»
spec = importlib.util.spec_from_file_location('server', str(Path(__file__).resolve().parents[1] / 'server.py'))
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=s.MADRID)
G = 'https://www.googleapis.com/auth/'


def work(title, wid, day=None, **extra):
    value = {'title': title, 'id': wid, 'courseId': 'c1', **extra}
    if day:
        value['dueDate'] = {'year': 2026, 'month': 3, 'day': day}
        value.setdefault('dueTime', {'hours': 10})
    return value


ALL_SCOPES = types.SimpleNamespace(scopes=None)  # token antiguo sin lista: se intenta todo
OLD_TOKEN = types.SimpleNamespace(scopes=[G + 'classroom.courses.readonly',
                                          G + 'classroom.student-submissions.me.readonly'])


LOCAL = tempfile.TemporaryDirectory()  # memoria local de las pruebas (nunca la real del usuario)
NO_DRIVE = types.SimpleNamespace(scopes=list(s.SCOPES))  # todo menos Drive
WITH_DRIVE = types.SimpleNamespace(scopes=list(s.SCOPES) + [s.DRIVE_SCOPE])


def run_tool(tool, courses, data_by_course, *args, extra=None, creds=ALL_SCOPES, service='svc',
             drive_service=None, **kwargs):
    """Ejecuta una herramienta con clases, tareas, avisos y materiales simulados."""
    extra = extra or {}

    def fetcher(table):
        def fetch(service, course_id):
            value = table[course_id]
            if isinstance(value, Exception):
                raise value
            return value
        return fetch
    with patch.object(s, 'classroom', return_value=service), \
            patch.object(s, 'credentials', return_value=creds), \
            patch.object(s, 'active_courses', return_value=courses), \
            patch.object(s, 'all_courses', return_value=courses), \
            patch.object(s, 'course_data', side_effect=fetcher(data_by_course)), \
            patch.object(s, 'course_announcements', side_effect=fetcher(extra.get('avisos', {}))), \
            patch.object(s, 'course_materials', side_effect=fetcher(extra.get('materiales', {}))), \
            patch.object(s, 'course_topics', side_effect=lambda svc, cid: extra.get('temas', {}).get(cid, {})), \
            patch.object(s, 'now', return_value=NOW), \
            patch.object(s, 'drive', return_value=drive_service), \
            patch.object(s, 'STATE_FILE', Path(LOCAL.name) / 'estado.json'), \
            patch.object(s, 'SNAPSHOT_FILE', Path(LOCAL.name) / 'instantanea.json'):
        value = tool(*args, **kwargs)
        return value if isinstance(value, list) else json.loads(value)


class Dates(unittest.TestCase):
    def test_due_dates_in_madrid(self):
        self.assertEqual(s.due_date({'dueDate': {'year': 2026, 'month': 1, 'day': 1},
                                     'dueTime': {'hours': 23, 'minutes': 30}}), '2026-01-02T00:30+01:00')
        self.assertEqual(s.due_date({'dueDate': {'year': 2026, 'month': 7, 'day': 1},
                                     'dueTime': {'hours': 23, 'minutes': 30}}), '2026-07-02T01:30+02:00')
        self.assertIsNone(s.due_date({}))
        # Sin hora: la API la fija a las 23:59 UTC.
        self.assertEqual(s.due_date({'dueDate': {'year': 2026, 'month': 1, 'day': 1}}), '2026-01-02T00:59+01:00')
        # TimeOfDay vacío = medianoche UTC (protobuf omite los ceros).
        self.assertEqual(s.due_date({'dueDate': {'year': 2026, 'month': 1, 'day': 1}, 'dueTime': {}}),
                         '2026-01-01T01:00+01:00')
        self.assertIsNone(s.due_date({'dueDate': {'year': 2026, 'month': 2, 'day': 30}}))
        # «24:00» es válido en TimeOfDay: fin del día, no un error.
        self.assertEqual(s.due_date({'dueDate': {'year': 2026, 'month': 1, 'day': 1}, 'dueTime': {'hours': 24}}),
                         '2026-01-02T01:00+01:00')

    def test_google_timestamps(self):
        self.assertEqual(s.parse_timestamp('2026-03-01T09:15:30.123456789Z'), '2026-03-01T10:15+01:00')
        self.assertIsNone(s.parse_timestamp('basura'))
        self.assertIsNone(s.parse_timestamp(None))


class Format(unittest.TestCase):
    def test_compact_does_not_leak_raw_fields(self):
        with patch.object(s, 'now', return_value=NOW):
            value = s.compact({'title': 'Redes', 'materials': ['privado'], 'maxPoints': 10, 'id': 'w'},
                              {'state': 'TURNED_IN', 'assignedGrade': 0, 'draftGrade': 7, 'id': 'x'})
        self.assertEqual(value, {'titulo': 'Redes', 'id_clase': None, 'id_tarea': 'w', 'entrega_madrid': None,
                                 'entrega_legible': None, 'dias_restantes': None, 'estado': 'Entregada', 'vencida': False, 'con_retraso': False,
                                 'nota': 0, 'nota_maxima': 10, 'enlace': None})

    def test_overdue_only_when_pending(self):
        with patch.object(s, 'now', return_value=NOW):
            self.assertTrue(s.compact(work('a', '1', day=1), {'state': 'NEW', 'late': True})['vencida'])
            self.assertFalse(s.compact(work('a', '1', day=1), {'state': 'TURNED_IN'})['vencida'])
            self.assertFalse(s.compact(work('a', '1', day=20), {'state': 'NEW'})['vencida'])
            self.assertFalse(s.compact(work('a', '1'), {'state': 'NEW'})['vencida'])

    def test_materials(self):
        items = [{'driveFile': {'driveFile': {'title': 'Guion', 'alternateLink': 'https://d'}, 'shareMode': 'VIEW'}},
                 {'link': {'url': 'https://l', 'title': 'Web'}},
                 {'form': {'formUrl': 'https://f', 'title': 'Test'}},
                 {'youtubeVideo': {'alternateLink': 'https://y'}}]
        self.assertEqual(s.materials(items), [
            {'tipo': 'Drive', 'titulo': 'Guion', 'enlace': 'https://d'},
            {'tipo': 'Enlace', 'titulo': 'Web', 'enlace': 'https://l'},
            {'tipo': 'Formulario', 'titulo': 'Test', 'enlace': 'https://f'},
            {'tipo': 'YouTube', 'titulo': 'Sin título', 'enlace': 'https://y'}])

    def test_errors_hide_details(self):
        self.assertEqual(s.safe_error(HttpError(401)), s.REAUTH)
        self.assertIn('denegado', s.safe_error(HttpError(403)))
        self.assertIn('No existe', s.safe_error(HttpError(404)))
        self.assertIn('limitando', s.safe_error(HttpError(429)))
        self.assertNotIn('interno', s.safe_error(HttpError(500)))
        self.assertEqual(s.safe_error(RefreshError('x')), s.REAUTH)


class Permissions(unittest.TestCase):
    def test_aliases_accepted(self):
        self.assertEqual(s.missing_permissions([G + 'classroom.courses.readonly',
                                                G + 'classroom.student-submissions.me.readonly']), [])
        self.assertEqual(s.missing_permissions(s.SCOPES), [])
        self.assertEqual(s.missing_permissions(s.SCOPES, s.OPTIONAL), ['drive'])  # Drive solo con --drive
        self.assertEqual(s.missing_permissions(s.SCOPES + [s.DRIVE_SCOPE], s.OPTIONAL), [])
        self.assertEqual(s.missing_permissions(s.SCOPES[:2], s.OPTIONAL), ['avisos', 'materiales', 'temas', 'drive'])
        self.assertEqual(s.missing_permissions([G + 'classroom.courses.readonly']), ['tareas y entregas'])
        self.assertEqual(len(s.missing_permissions(None)), 2)

    def test_credentials(self):
        class FakeCreds:
            def __init__(self, scopes, valid=True, refresh_token='r'):
                self.scopes, self.valid, self.refresh_token = scopes, valid, refresh_token
                self.refreshed = False

            def refresh(self, request):
                self.refreshed, self.valid = True, True

            def to_json(self):
                return json.dumps({'token': 'nuevo', 'scopes': self.scopes})

        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / 'token.json'
            with patch.object(s, 'TOKEN', token), patch.object(s, 'DATA', Path(tmp)):
                s.forget_credentials()
                with self.assertRaises(s.AuthorizationRequired):
                    s.credentials()  # sin token
                token.write_text('{}')
                for creds in (FakeCreds([G + 'classroom.courses.readonly']),
                              FakeCreds(s.SCOPES, valid=False, refresh_token=None)):
                    s.forget_credentials()
                    loader = types.SimpleNamespace(from_authorized_user_file=lambda path, c=creds: c)
                    with patch.object(s, 'Credentials', loader), self.assertRaises(s.AuthorizationRequired):
                        s.credentials()
                expired = FakeCreds(s.SCOPES, valid=False)
                s.forget_credentials()
                loader = types.SimpleNamespace(from_authorized_user_file=lambda path: expired)
                with patch.object(s, 'Credentials', loader):
                    self.assertIs(s.credentials(), expired)
                self.assertTrue(expired.refreshed)
                self.assertEqual(json.loads(token.read_text())['token'], 'nuevo')
                self.assertEqual(os.stat(token).st_mode & 0o777, 0o600)
                self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ['token.json'])  # sin temporales
                s.forget_credentials()
                # La fecha de autorización sobrevive a las renovaciones y alimenta el aviso de caducidad.
                s.write_token(FakeCreds(s.SCOPES), authorized_at='2026-03-04T10:00:00+00:00')
                s.write_token(FakeCreds(s.SCOPES))
                self.assertEqual(json.loads(token.read_text())['autorizado_el'], '2026-03-04T10:00:00+00:00')
                self.assertIsNone(s.token_warning())  # desactivado por defecto
                with patch.object(s, 'EXPIRY_DAYS', 7):
                    with patch.object(s, 'token_age', return_value=s.timedelta(days=6, hours=6)):
                        self.assertIn('unas 18 h', s.token_warning())
                        self.assertIn('aviso_token', json.loads(s.output({'a': 1})))
                        self.assertEqual(s.output([1]), '[1]')
                    with patch.object(s, 'token_age', return_value=s.timedelta(days=2)):
                        self.assertIsNone(s.token_warning())


class Tools(unittest.TestCase):
    courses = [{'name': 'Redes', 'id': 'a'}, {'name': 'BD', 'id': 'b'}]

    def test_pending_partial_and_review(self):
        data = {'a': [(work('Pendiente', '1', day=12), {'state': 'NEW'}),
                      (work('Vencida', '2', day=1), {'state': 'RECLAIMED_BY_STUDENT'}),
                      (work('Corregida', '3'), {'state': 'RETURNED'}),
                      (work('Comprobar', '4'), None)],
                'b': RuntimeError('sensible')}
        result = run_tool(s.pendientes, self.courses, data)
        self.assertEqual([x['titulo'] for x in result['pendientes']], ['Vencida', 'Pendiente'])
        self.assertEqual(result['resumen'], {'total': 2, 'vencidas': 1, 'hoy': 0, 'manana': 0,
                                             'proximos_7_dias': 1, 'mas_adelante': 0, 'sin_fecha': 0, 'vencidas_hace_mas_de_30_dias': 0})
        self.assertEqual(result['ahora_madrid'], 'mar 10 mar, 12:00')
        self.assertEqual(result['pendientes'][1]['dias_restantes'], 2)
        self.assertEqual(result['pendientes'][1]['entrega_legible'], 'jue 12 mar, 11:00')
        self.assertEqual(result['revisar_estado'][0]['titulo'], 'Comprobar')
        self.assertEqual(result['clases_no_consultadas'], [{'clase': 'BD', 'error': s.safe_error(RuntimeError())}])
        self.assertNotIn('sensible', json.dumps(result))
        self.assertNotIn('sin_fecha', result)

    def test_pending_window_keeps_undated_apart(self):
        data = {'a': [(work('Pronto', '1', day=12), {'state': 'NEW'}),
                      (work('Lejos', '2', day=30), {'state': 'NEW'}),
                      (work('Sin fecha', '3'), {'state': 'CREATED'})], 'b': []}
        result = run_tool(s.pendientes, self.courses, data, dias=7)
        self.assertEqual([x['titulo'] for x in result['pendientes']], ['Pronto'])
        self.assertEqual([x['titulo'] for x in result['sin_fecha']], ['Sin fecha'])
        self.assertIn('error', run_tool(s.pendientes, self.courses, data, dias=-1))

    def test_auth_error_in_one_class_stops_everything(self):
        result = run_tool(s.pendientes, self.courses, {'a': [], 'b': HttpError(401)})
        self.assertEqual(result, {'error': s.REAUTH})
        with patch.object(s, 'classroom', side_effect=RefreshError('privado')):
            self.assertEqual(json.loads(s.pendientes())['error'], s.REAUTH)

    def test_search_all_words_across_kinds(self):
        data = {'a': [(work('Práctica de Subredes', '1', day=5), {'state': 'NEW'}),
                      (work('Ejercicios', '2', description='Repaso de SUBREDES y máscaras'), {'state': 'TURNED_IN'}),
                      (work('Otra', '3'), {'state': 'NEW'})], 'b': []}
        extra = {'avisos': {'a': [{'text': 'El examen de subredes se retrasa', 'creationTime': '2026-03-01T10:00:00Z'}],
                            'b': HttpError(403)},
                 'materiales': {'a': [{'title': 'Apuntes subredes', 'updateTime': '2026-02-01T10:00:00Z'}], 'b': []}}
        result = run_tool(s.buscar, self.courses, data, 'subredés', limite=1, extra=extra)
        self.assertEqual(result['total_tareas'], 2)
        self.assertEqual([x['titulo'] for x in result['tareas']], ['Práctica de Subredes'])
        self.assertEqual(result['avisos'][0]['texto'], 'El examen de subredes se retrasa')
        self.assertEqual(result['materiales'][0]['titulo'], 'Apuntes subredes')
        self.assertEqual(result['clases_no_consultadas'],
                         [{'clase': 'BD', 'error': s.safe_error(HttpError(403)), 'contenido': 'avisos'}])
        both = run_tool(s.buscar, self.courses, data, 'mascaras repaso', extra=extra)
        self.assertEqual([x['titulo'] for x in both['tareas']], ['Ejercicios'])
        old = run_tool(s.buscar, self.courses, data, 'subredes', creds=OLD_TOKEN)
        self.assertEqual(old['sin_permiso'], ['avisos', 'materiales', 'temas'])
        self.assertNotIn('avisos', old)
        self.assertIn('error', run_tool(s.buscar, self.courses, data, '  '))
        self.assertIn('error', run_tool(s.buscar, self.courses, data, '\u0301'))  # solo una tilde suelta
        self.assertFalse(s.matches_words('\u0301', 'lo que sea'))

    def test_grades(self):
        data = {'a': [(work('Examen', '1', day=2, maxPoints=10), {'state': 'RETURNED', 'assignedGrade': 7}),
                      (work('Práctica', '2', day=5, maxPoints=5), {'state': 'RETURNED', 'assignedGrade': 5}),
                      (work('Sin puntos', '3'), {'state': 'RETURNED', 'assignedGrade': 1}),
                      (work('Sin corregir', '4', maxPoints=10), {'state': 'TURNED_IN'})],
                'b': [(work('Nada', '5', maxPoints=10), {'state': 'NEW'})]}
        result = run_tool(s.notas, self.courses, data)
        bd, redes = result['clases']
        self.assertEqual((bd['clase'], bd['tareas_calificadas'], bd['porcentaje_estimado']), ('BD', 0, None))
        self.assertEqual((redes['puntos'], redes['puntos_maximos'], redes['porcentaje_estimado']), (12, 15, 80.0))
        self.assertTrue(redes['metodo'].startswith('puntos totales'))
        self.assertEqual([n['titulo'] for n in redes['notas']], ['Examen', 'Práctica', 'Sin puntos'])
        one = run_tool(s.notas, self.courses, data, clase='redes')
        self.assertEqual([c['clase'] for c in one['clases']], ['Redes'])

    def test_task_detail_by_names_with_rubric(self):
        class Call:
            def __init__(self, value):
                self.value = value

            def execute(self, num_retries=0):
                return self.value

        submission = {'state': 'TURNED_IN', 'late': True, 'alternateLink': 'https://e',
                      'assignedRubricGrades': {'c1': {'criterionId': 'c1', 'levelId': 'l2', 'points': 4}},
                      'assignmentSubmission': {'attachments': [{'driveFile': {'title': 'mio.pdf',
                                                                              'alternateLink': 'https://m'}}]},
                      'submissionHistory': [{'stateHistory': {'state': 'CREATED'}},
                                            {'stateHistory': {'state': 'TURNED_IN',
                                                              'stateTimestamp': '2026-03-02T08:00:00Z'}},
                                            {'gradeHistory': {'pointsEarned': 3}}]}
        rubrics = {'rubrics': [{'criteria': [{'id': 'c1', 'title': 'Claridad', 'levels': [
            {'id': 'l1', 'title': 'Bajo', 'points': 1}, {'id': 'l2', 'title': 'Alto', 'points': 4}]}]}]}
        service = types.SimpleNamespace(courses=lambda: types.SimpleNamespace(
            courseWork=lambda: types.SimpleNamespace(rubrics=lambda: types.SimpleNamespace(
                list=lambda **k: Call(rubrics)))))
        data = {'a': [(work('Memoria final', 'w1', day=1, description='x' * 13000, workType='ASSIGNMENT',
                            materials=[{'link': {'url': 'https://l', 'title': 'Guía'}}]), submission),
                      (work('Memoria inicial', 'w2'), None)], 'b': []}
        result = run_tool(s.detalle_tarea, self.courses, data, 'REDES', 'memoria final', service=service)
        self.assertEqual((result['clase'], result['tipo']), ('Redes', 'Tarea'))
        self.assertEqual(len(result['enunciado']), s.MAX_DESCRIPTION + 1)
        self.assertEqual(result['materiales'][0]['titulo'], 'Guía')
        self.assertEqual(result['adjuntos_entregados'][0]['titulo'], 'mio.pdf')
        self.assertEqual(result['entregada_el_madrid'], '2026-03-02T09:00+01:00')
        self.assertEqual((result['rubrica'][0]['tu_nivel'], result['rubrica'][0]['tus_puntos']), ('Alto', 4))
        self.assertTrue(result['con_retraso'])
        self.assertNotIn('respuesta_corta', result)
        ambiguous = run_tool(s.detalle_tarea, self.courses, data, 'redes', 'memoria', service=service)
        self.assertIn('Varias tareas', ambiguous['error'])
        self.assertIn('error', run_tool(s.detalle_tarea, self.courses, data, 'redes', ' '))

    def test_course_resolution(self):
        courses = [{'name': 'Redes Locales', 'section': '2º SMR', 'id': '111'},
                   {'name': 'Redes', 'id': '222'}, {'name': 'Sistemas Operativos', 'id': '333'}]
        archived = courses + [{'name': 'Montaje de Equipos', 'id': '444', 'courseState': 'ARCHIVED'}]
        with patch.object(s, 'active_courses', return_value=courses), \
                patch.object(s, 'all_courses', return_value=archived):
            self.assertEqual(s.resolve_course(None, 'montaje')['id'], '444')  # clase de otro curso
            self.assertEqual(s.resolve_course(None, '333')['name'], 'Sistemas Operativos')
            self.assertEqual(s.resolve_course(None, 'redes')['id'], '222')  # nombre exacto gana
            self.assertEqual(s.resolve_course(None, 'locales smr')['id'], '111')
            self.assertEqual(s.resolve_course(None, 'sistemas')['id'], '333')
            self.assertEqual(s.resolve_course(None, '999'), {'id': '999', 'name': '999'})  # ID no listado
            with self.assertRaisesRegex(s.UserError, 'Ninguna clase'):
                s.resolve_course(None, 'historia')
            with self.assertRaisesRegex(s.UserError, 'Varias clases'):
                s.resolve_course(None, 're')
        self.assertIn('Ninguna clase', run_tool(s.listar_tareas, self.courses, {}, 'historia')['error'])

    def test_announcements(self):
        extra = {'avisos': {
            'a': [{'text': 'Viejo', 'creationTime': '2026-01-01T10:00:00Z'},
                  {'text': 'Examen el lunes', 'updateTime': '2026-03-09T08:00:00.5Z', 'alternateLink': 'https://a'}],
            'b': [{'text': 'x' * 3000, 'creationTime': '2026-03-05T10:00:00Z'}, {'text': 'Sin fecha'}]}}
        result = run_tool(s.avisos, self.courses, {}, extra=extra)
        self.assertEqual(result['total'], 2)
        self.assertEqual([a['clase'] for a in result['avisos']], ['Redes', 'BD'])
        self.assertEqual(result['avisos'][0]['fecha_madrid'], '2026-03-09T09:00+01:00')
        self.assertEqual(len(result['avisos'][1]['texto']), s.MAX_TEXT + 1)
        self.assertEqual(run_tool(s.avisos, self.courses, {}, clase='redes', dias=365, extra=extra)['total'], 2)
        self.assertIn('autorizar', run_tool(s.avisos, self.courses, {}, extra=extra, creds=OLD_TOKEN)['error'])

    def test_materials_tool(self):
        extra = {'materiales': {'a': [{'title': 'Tema 1', 'creationTime': '2026-01-01T10:00:00Z'},
                                      {'title': 'Tema 2', 'creationTime': '2026-02-01T10:00:00Z',
                                       'materials': [{'link': {'url': 'https://t2'}}]}]}}
        result = run_tool(s.materiales, self.courses, {}, 'redes', extra=extra)
        self.assertEqual([m['titulo'] for m in result['materiales']], ['Tema 2', 'Tema 1'])
        self.assertEqual(result['materiales'][0]['materiales'][0]['enlace'], 'https://t2')

    def test_news(self):
        data = {'a': [(work('Nueva', '1', day=20, creationTime='2026-03-08T10:00:00Z'), {'state': 'NEW'}),
                      (work('Antigua', '2', creationTime='2026-01-08T10:00:00Z'), {'state': 'NEW'})], 'b': []}
        extra = {'avisos': {'a': [{'text': 'Hola', 'creationTime': '2026-03-09T10:00:00Z'}], 'b': []},
                 'materiales': {'a': [], 'b': [{'title': 'Tema 3', 'updateTime': '2026-03-07T10:00:00Z'}]}}
        result = run_tool(s.novedades, self.courses, data, extra=extra)
        self.assertEqual([(n['tipo'], n['clase']) for n in result['novedades']],
                         [('aviso', 'Redes'), ('tarea', 'Redes'), ('material', 'BD')])
        self.assertEqual(result['novedades'][1]['titulo'], 'Nueva')
        old = run_tool(s.novedades, self.courses, data, creds=OLD_TOKEN)
        self.assertEqual((old['total'], old['sin_permiso']), (1, ['avisos', 'materiales']))
        self.assertIn('error', run_tool(s.novedades, self.courses, data, dias=0))


    def test_agenda_and_returned_without_grade(self):
        data = {'a': [(work('Hoy', '1', day=10, dueTime={'hours': 20}), {'state': 'NEW'}),
                      (work('Mañana', '2', day=11), {'state': 'NEW'}),
                      (work('Lejos', '3', day=30), {'state': 'NEW'}),
                      (work('Sin fecha', '4'), {'state': 'NEW'}),
                      (work('Rehacer', '5', maxPoints=10), {'state': 'RETURNED'}),
                      (work('Corregida', '6', maxPoints=10), {'state': 'RETURNED', 'assignedGrade': 9})], 'b': []}
        result = run_tool(s.pendientes, self.courses, data)
        self.assertEqual(result['resumen'], {'total': 4, 'vencidas': 0, 'hoy': 1, 'manana': 1,
                                             'proximos_7_dias': 0, 'mas_adelante': 1, 'sin_fecha': 1, 'vencidas_hace_mas_de_30_dias': 0})
        self.assertEqual([x['titulo'] for x in result['devueltas_sin_nota']], ['Rehacer'])

    def test_weighted_grades(self):
        course = {'name': 'Redes', 'id': 'a', 'gradebookSettings': {
            'calculationType': 'WEIGHTED_CATEGORIES',
            'gradeCategories': [{'id': 'ex', 'name': 'Exámenes', 'weight': 600000},
                                {'id': 'pr', 'name': 'Prácticas', 'weight': 400000},
                                {'id': 'ac', 'name': 'Actitud', 'weight': 0}]}}
        ex, pr = {'id': 'ex', 'name': 'Exámenes'}, {'id': 'pr', 'name': 'Prácticas'}
        data = {'a': [(work('Examen 1', '1', day=2, maxPoints=10, gradeCategory=ex), {'assignedGrade': 5}),
                      (work('Práctica 1', '2', day=3, maxPoints=10, gradeCategory=pr), {'assignedGrade': 10}),
                      (work('Suelta', '3', day=4, maxPoints=10), {'assignedGrade': 0})]}
        result = run_tool(s.notas, [course], data)['clases'][0]
        # 60 % de 50 + 40 % de 100 = 70; la suma simple daría 50.
        self.assertEqual(result['porcentaje_estimado'], 70.0)
        self.assertEqual(result['sin_categoria_excluidas'], 1)
        self.assertEqual([c['categoria'] for c in result['categorias']], ['Exámenes', 'Prácticas'])
        self.assertEqual(result['notas'][0]['categoria'], 'Exámenes')
        only_exams = {'a': data['a'][:1]}
        self.assertEqual(run_tool(s.notas, [course], only_exams)['clases'][0]['porcentaje_estimado'], 50.0)

    def test_topics(self):
        data = {'a': [(work('Ejercicios', '1', topicId='t4'), {'state': 'NEW'}),
                      (work('Otra', '2', topicId='t1'), {'state': 'NEW'})], 'b': []}
        extra = {'temas': {'a': {'t4': 'Tema 4 - Subredes', 't1': 'Tema 1'}},
                 'avisos': {'a': [], 'b': []}, 'materiales': {'a': [], 'b': []}}
        found = run_tool(s.buscar, self.courses, data, 'tema 4', extra=extra)
        self.assertEqual([(x['titulo'], x['tema']) for x in found['tareas']], [('Ejercicios', 'Tema 4 - Subredes')])
        listed = run_tool(s.listar_tareas, self.courses, data, 'redes', extra=extra)
        self.assertEqual((listed['total'], listed['tareas'][1]['tema']), (2, 'Tema 1'))


    def test_news_includes_new_grades_and_returns(self):
        graded = {'state': 'RETURNED', 'assignedGrade': 8, 'submissionHistory': [
            {'stateHistory': {'state': 'TURNED_IN', 'stateTimestamp': '2026-02-01T10:00:00Z'}},
            {'gradeHistory': {'gradeChangeType': 'DRAFT_GRADE_POINTS_EARNED_CHANGE', 'gradeTimestamp': '2026-03-09T09:00:00Z'}},
            {'gradeHistory': {'gradeChangeType': 'ASSIGNED_GRADE_POINTS_EARNED_CHANGE', 'gradeTimestamp': '2026-03-09T10:00:00Z'}}]}
        returned = {'state': 'RETURNED', 'submissionHistory': [
            {'stateHistory': {'state': 'RETURNED', 'stateTimestamp': '2026-03-08T10:00:00Z'}}]}
        old = {'state': 'RETURNED', 'assignedGrade': 5, 'submissionHistory': [
            {'gradeHistory': {'gradeChangeType': 'ASSIGNED_GRADE_POINTS_EARNED_CHANGE', 'gradeTimestamp': '2026-01-09T10:00:00Z'}}]}
        data = {'a': [(work('Examen', '1', creationTime='2026-01-01T10:00:00Z', maxPoints=10), graded),
                      (work('Memoria', '2', creationTime='2026-01-01T10:00:00Z', maxPoints=10), returned),
                      (work('Vieja', '3', creationTime='2026-01-01T10:00:00Z'), old)], 'b': []}
        result = run_tool(s.novedades, self.courses, data, extra={'avisos': {'a': [], 'b': []},
                                                                 'materiales': {'a': [], 'b': []}})
        self.assertEqual([(n['tipo'], n['titulo']) for n in result['novedades']],
                         [('nota', 'Examen'), ('devuelta', 'Memoria')])
        self.assertEqual(result['novedades'][0]['fecha_madrid'], '2026-03-09T11:00+01:00')
        limited = run_tool(s.novedades, self.courses, data, limite=1, creds=OLD_TOKEN)
        self.assertEqual((len(limited['novedades']), limited['total']), (1, 2))

    def test_search_in_attachment_names(self):
        data = {'a': [(work('Apuntes', '1', materials=[{'driveFile': {'driveFile': {'title': 'Tema4_OSPF_BGP.pdf'}}}]),
                       {'state': 'NEW'})], 'b': []}
        result = run_tool(s.buscar, self.courses, data, 'ospf', creds=OLD_TOKEN)
        self.assertEqual([x['titulo'] for x in result['tareas']], ['Apuntes'])

    def test_filters_limits_and_extras(self):
        data = {'a': [(work(f'T{i}', str(i), day=1), {'state': 'NEW'}) for i in range(5)]
                + [(work('Zombi', 'z', dueDate={'year': 2025, 'month': 10, 'day': 1}), {'state': 'NEW'}),
                   (work('Corrigiendo', 'c', maxPoints=10), {'state': 'TURNED_IN'}),
                   (work('Test', 'q', workType='MULTIPLE_CHOICE_QUESTION', maxPoints=1,
                         multipleChoiceQuestion={'choices': ['A', 'B']}),
                    {'state': 'RETURNED', 'assignedGrade': 1, 'alternateLink': 'https://e',
                     'multipleChoiceSubmission': {'answer': 'B'},
                     'submissionHistory': [{'stateHistory': {'state': 'RETURNED',
                                                              'stateTimestamp': '2026-03-03T10:00:00Z'}}]})],
                'b': [(work('De BD', 'x', day=1), {'state': 'NEW'})]}
        listed = run_tool(s.listar_tareas, self.courses, data, 'redes', limite=2)
        self.assertEqual((listed['total'], len(listed['tareas'])), (8, 2))
        only_bd = run_tool(s.pendientes, self.courses, data, clase='bd')
        self.assertEqual([x['titulo'] for x in only_bd['pendientes']], ['De BD'])
        redes = run_tool(s.pendientes, self.courses, data, clase='redes')
        self.assertEqual(redes['resumen']['vencidas_hace_mas_de_30_dias'], 1)
        grades = run_tool(s.notas, self.courses, data, clase='redes')['clases'][0]
        self.assertEqual(grades['pendientes_de_corregir'], 1)
        detail = run_tool(s.detalle_tarea, self.courses, data, 'redes', 'test', service=None)
        self.assertEqual((detail['opciones'], detail['respuesta_test']), (['A', 'B'], 'B'))
        self.assertEqual(detail['devuelta_el_madrid'], '2026-03-03T11:00+01:00')
        self.assertIn('error', run_tool(s.listar_tareas, self.courses, data, 'redes', limite=0))


def office(files):
    import zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A_NS = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
S_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
DOCX = office({'word/document.xml': f'<w:document {W_NS}><w:body><w:p><w:r><w:t>Práctica 4: </w:t></w:r>'
                                    '<w:r><w:t>DHCP</w:t></w:r></w:p><w:p><w:r><w:t>Ejercicio 2</w:t></w:r></w:p>'
                                    '</w:body></w:document>'})
PPTX = office({f'ppt/slides/slide{n}.xml': f'<p:sld xmlns:p="x" {A_NS}><a:p><a:r><a:t>Diapo {n}</a:t></a:r></a:p></p:sld>'
               for n in (1, 2, 10)})
XLSX = office({'xl/sharedStrings.xml': f'<sst {S_NS}><si><t>Red</t></si><si><t>Máscara</t></si></sst>',
               'xl/worksheets/sheet1.xml': f'<worksheet {S_NS}><sheetData><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>'
                                           '<row><c t="inlineStr"><is><t>LAN</t></is></c><c><v>24</v></c></row></sheetData></worksheet>'})


class Readers(unittest.TestCase):
    def setUp(self):
        import lectores
        self.l = lectores

    def test_office_and_notebooks(self):
        self.assertEqual(self.l.extract(DOCX, 'p4.docx'), [(None, 'Práctica 4: DHCP\nEjercicio 2')])
        self.assertEqual([label for label, _ in self.l.extract(PPTX, 'tema.pptx')],
                         ['diapositiva 1', 'diapositiva 2', 'diapositiva 3'])  # slide10 va después de slide2
        self.assertIn('Diapo 10', self.l.extract(PPTX, 'tema.pptx')[2][1])
        self.assertEqual(self.l.extract(XLSX, 'notas.xlsx')[0][1].splitlines(), ['Red;Máscara', 'LAN;24'])
        notebook = json.dumps({'cells': [{'cell_type': 'markdown', 'source': ['# Título']},
                                         {'cell_type': 'code', 'source': 'print(1)'}]}).encode()
        self.assertEqual(self.l.extract(notebook, 'a.ipynb')[0][1], '# Título\n\n```python\nprint(1)\n```')
        self.assertEqual(self.l.extract('configuración'.encode('cp1252'), 'r1.conf')[0][1], 'configuración')

    def test_rejections_and_limits(self):
        for data, name in ((b'x', 'viejo.doc'), (b'x', 'video.mp4'), (b'no es zip', 'a.docx')):
            with self.assertRaises(self.l.Unsupported):
                self.l.extract(data, name)
        bundle = office({'a.sql': 'SELECT 1;', 'b.txt': 'hola'})
        self.assertEqual([e['ruta'] for e in self.l.list_zip(bundle)], ['a.sql', 'b.txt'])
        self.assertEqual(self.l.zip_member(bundle, 'a.sql'), b'SELECT 1;')
        with patch.object(self.l, 'MAX_ZIP_ENTRIES', 1), self.assertRaises(self.l.Unsupported):
            self.l.list_zip(bundle)  # defensa contra ZIP bomba
        with patch.object(self.l, 'MAX_MEMBER', 3), self.assertRaises(self.l.Unsupported):
            self.l.zip_member(bundle, 'a.sql')

    def test_paginate(self):
        parts = self.l.paginate([('página 1', 'a' * 50), ('página 2', 'b' * 50), ('página 3', 'c' * 50)], limit=120)
        self.assertEqual([(p['desde'], p['hasta']) for p in parts], [('página 1', 'página 2'), ('página 3', 'página 3')])
        self.assertIn('--- página 2 ---', parts[0]['texto'])
        self.assertEqual(len(self.l.paginate([(None, 'x' * 250)], limit=100)), 3)


class Call:
    def __init__(self, value):
        self.value = value

    def execute(self, num_retries=0):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class FakeDrive:
    def __init__(self, files, comments=None):
        self._files, self._comments = files, comments or {}

    def files(self):
        return self

    def get(self, fileId, fields=None, supportsAllDrives=True):
        return Call(self._files[fileId]['meta'])

    def get_media(self, fileId, supportsAllDrives=True):
        return Call(self._files[fileId]['data'])

    def export(self, fileId, mimeType):
        return Call(self._files[fileId].get('exports', {}).get(mimeType, HttpError(400)))

    def comments(self):
        return types.SimpleNamespace(list=lambda **k: Call({'comments': self._comments.get(k['fileId'], [])}))


ID = 'A' * 20
DOC_MIME = 'application/vnd.google-apps.document'


class ReadAttachment(unittest.TestCase):
    def read(self, drive_files, *args, creds=WITH_DRIVE, comments=None, **kwargs):
        return run_tool(s.leer_adjunto, [], {}, *args, creds=creds, drive_service=FakeDrive(drive_files, comments), **kwargs)

    def test_requires_drive_permission(self):
        result = self.read({}, ID, creds=NO_DRIVE)
        self.assertIn('autorizar --drive', result['error'])

    def test_google_doc_falls_back_to_plain_text_and_paginates(self):
        files = {ID: {'meta': {'name': 'Guion', 'mimeType': DOC_MIME, 'webViewLink': 'https://d'},
                      'exports': {'text/plain': ('párrafo ' * 2000).encode()}}}  # sin markdown: usa texto
        first = self.read(files, f'https://docs.google.com/document/d/{ID}/edit')
        self.assertEqual((first['archivo'], first['parte'], first['total_partes']), ('Guion', 1, 2))
        self.assertIn('parte=2', first['siguiente'])
        second = self.read(files, ID, parte=2)
        self.assertNotIn('siguiente', second)
        self.assertIn('Solo hay 2', self.read(files, ID, parte=3)['error'])

    def test_office_zip_image_and_comments(self):
        files = {ID: {'meta': {'name': 'p4.docx', 'mimeType': 'application/octet-stream', 'size': '100'}, 'data': DOCX},
                 'B' * 20: {'meta': {'name': 'p5.zip', 'mimeType': 'application/zip'}, 'data': office({'bd/schema.sql': 'CREATE TABLE t;'})},
                 'C' * 20: {'meta': {'name': 'red.png', 'mimeType': 'image/png'}, 'data': b'\x89PNG'},
                 'D' * 20: {'meta': {'name': 'enorme.pdf', 'mimeType': 'application/pdf', 'size': str(10 ** 9)}},
                 'E' * 20: {'meta': {'name': 'atajo', 'mimeType': 'application/vnd.google-apps.shortcut',
                                     'shortcutDetails': {'targetId': ID}}}}
        comments = {ID: [{'author': {'displayName': 'Profe'}, 'content': 'Falta la máscara',
                          'quotedFileContent': {'value': 'DHCP'}, 'replies': []}]}
        doc = self.read(files, ID, comments=comments, comentarios=True)
        self.assertEqual(doc['texto'], 'Práctica 4: DHCP\nEjercicio 2')
        self.assertEqual(doc['comentarios'][0]['comentario'], 'Falta la máscara')
        listing = self.read(files, 'B' * 20)
        self.assertEqual(listing['contenido_zip'][0]['ruta'], 'bd/schema.sql')
        self.assertEqual(self.read(files, 'B' * 20, archivo_zip='bd/schema.sql')['texto'], 'CREATE TABLE t;')
        image = self.read(files, 'C' * 20)
        self.assertEqual((type(image[1]).__name__, image[1].format), ('Image', 'png'))
        self.assertIn('pesa más', self.read(files, 'D' * 20)['error'])
        self.assertEqual(self.read(files, 'E' * 20)['archivo'], 'p4.docx')  # sigue el acceso directo
        self.assertIn('id_drive', self.read(files, 'corto')['error'])


class Context(unittest.TestCase):
    courses = [{'name': 'Redes Locales', 'id': 'a'}, {'name': 'Bases de Datos', 'id': 'b'}]

    def test_acronyms_urls_and_time_left(self):
        with patch.object(s, 'active_courses', return_value=[{'name': '0225 - Montaje y mantenimiento de equipos (1º SMR)', 'id': '1'},
                                                             {'name': 'Bases de Datos', 'id': '2'}]):
            self.assertEqual(s.resolve_course(None, 'MME')['id'], '1')
            self.assertEqual(s.resolve_course(None, 'bd')['id'], '2')
            encoded = lambda v: base64.urlsafe_b64encode(v.encode()).decode().rstrip('=')
            url = f'https://classroom.google.com/u/1/c/{encoded("2")}/a/{encoded("777")}/details'
            self.assertEqual(s.parse_classroom_url(url), ('2', '777'))
            self.assertEqual(s.resolve_course(None, url)['id'], '2')
        self.assertEqual(s.parse_classroom_url('https://ejemplo.com'), (None, None))
        with patch.object(s, 'now', return_value=NOW):
            at = lambda **k: NOW + s.timedelta(**k)
            self.assertEqual(s.time_left(at(hours=29)), 'faltan 29 h')
            self.assertEqual(s.time_left(at(days=3)), 'faltan 3 días')
            self.assertEqual(s.time_left(at(minutes=20)), 'falta menos de 1 h')
            self.assertEqual(s.time_left(at(days=-2)), 'venció hace 2 días')

    def test_today(self):
        graded = {'state': 'RETURNED', 'assignedGrade': 9, 'submissionHistory': [{'gradeHistory': {
            'gradeChangeType': 'ASSIGNED_GRADE_POINTS_EARNED_CHANGE', 'gradeTimestamp': '2026-03-08T10:00:00Z'}}]}
        data = {'a': [(work('Hoy', '1', day=10, dueTime={'hours': 20}), {'state': 'NEW'}),
                      (work('Vencida', '2', day=7), {'state': 'NEW'}),
                      (work('Semana A', '3', day=15), {'state': 'NEW'}),
                      (work('Semana B', '4', day=15), {'state': 'CREATED'}),
                      (work('Lejos', '5', day=30), {'state': 'NEW'}),
                      (work('Rehacer', '6', maxPoints=10), {'state': 'RETURNED'}),
                      (work('Examen', '7', maxPoints=10), graded),
                      (work('Vacía', '8'), {'state': 'TURNED_IN'})], 'b': []}
        notices = {'a': [{'text': 'Mañana examen en el aula 3', 'creationTime': '2026-03-09T10:00:00Z'},
                         {'text': 'Buen trabajo', 'creationTime': '2026-03-10T09:00:00Z'},
                         {'text': 'Viejo', 'creationTime': '2026-02-01T10:00:00Z'}], 'b': []}
        result = run_tool(s.hoy, self.courses, data, extra={'avisos': notices})
        titles = lambda key: [i['titulo'] for i in result[key]]
        self.assertEqual(titles('urgente_48h'), ['Hoy'])
        self.assertEqual(result['urgente_48h'][0]['faltan'], 'faltan 9 h')  # 20:00 UTC = 21:00 en Madrid
        self.assertEqual(titles('vencidas_ultima_semana'), ['Vencida'])
        self.assertEqual(titles('resto_de_la_semana'), ['Semana A', 'Semana B'])
        self.assertEqual(titles('devueltas_sin_nota'), ['Rehacer'])
        self.assertEqual(titles('notas_ultimos_7_dias'), ['Examen'])
        self.assertEqual(titles('entregadas_sin_adjunto'), ['Vacía'])
        self.assertEqual([n['importante'] for n in result['avisos_ultimos_3_dias']], [True, False])
        self.assertEqual(result['dias_cargados'], [{'dia': 'dom 15 mar', 'entregas': ['[Redes Locales] Semana A',
                                                                                      '[Redes Locales] Semana B']}])

    def test_subject_overview_by_topic(self):
        data = {'a': [(work('Subredes', '1', day=12, topicId='t1', maxPoints=10), {'state': 'NEW'}),
                      (work('Examen', '2', topicId='t1', maxPoints=10), {'state': 'RETURNED', 'assignedGrade': 8}),
                      (work('Suelta', '3'), {'state': 'TURNED_IN'})]}
        extra = {'temas': {'a': {'t1': 'Tema 1 - IP'}},
                 'materiales': {'a': [{'title': 'Apuntes IP', 'topicId': 't1', 'creationTime': '2026-01-01T10:00:00Z',
                                       'materials': [{'driveFile': {'driveFile': {'id': ID, 'title': 'ip.pdf'}}}]}]},
                 'avisos': {'a': [{'text': 'Examen el lunes', 'creationTime': '2026-03-01T10:00:00Z'}]}}
        result = run_tool(s.asignatura, self.courses, data, 'redes', extra=extra)
        self.assertEqual([t['tema'] for t in result['temas']], ['Tema 1 - IP', 'Sin tema'])
        tema = result['temas'][0]
        self.assertEqual([x['titulo'] for x in tema['tareas']], ['Subredes', 'Examen'])
        self.assertEqual(tema['materiales'][0]['adjuntos'][0]['id_drive'], ID)
        self.assertEqual((result['resumen']['pendientes'], result['resumen']['pendientes_de_corregir'],
                          result['resumen']['porcentaje_estimado']), (1, 1, 80.0))
        self.assertEqual(result['avisos_recientes'][0]['texto'], 'Examen el lunes')

    def test_detail_stitches_topic_materials_notices_and_comments(self):
        mine = {'state': 'TURNED_IN', 'assignmentSubmission': {'attachments': [{'driveFile': {'id': ID, 'title': 'mio.docx'}}]}}
        data = {'a': [(work('Práctica 4 DHCP', 'w', day=12, topicId='t4',
                            materials=[{'driveFile': {'driveFile': {'id': 'B' * 20, 'title': 'enunciado.pdf'}}}]), mine)]}
        extra = {'temas': {'a': {'t4': 'Tema 4'}},
                 'materiales': {'a': [{'title': 'Apuntes DHCP', 'topicId': 't4'}, {'title': 'Otro', 'topicId': 't1'}]},
                 'avisos': {'a': [{'text': 'La práctica de DHCP se aplaza al viernes', 'creationTime': '2026-03-05T10:00:00Z'},
                                  {'text': 'Excursión', 'creationTime': '2026-03-05T10:00:00Z'}]}}
        no_drive = run_tool(s.detalle_tarea, self.courses, data, 'redes', 'dhcp', extra=extra, creds=NO_DRIVE, service=None)
        self.assertEqual([m['titulo'] for m in no_drive['materiales_del_tema']], ['Apuntes DHCP'])
        self.assertEqual([a['texto'] for a in no_drive['avisos_relacionados']], ['La práctica de DHCP se aplaza al viernes'])
        self.assertIn('autorizar --drive', no_drive['lectura_de_adjuntos'])
        self.assertEqual(no_drive['materiales'][0]['id_drive'], 'B' * 20)
        comments = {ID: [{'author': {'displayName': 'Profe'}, 'content': 'Revisa el rango'}]}
        with_drive = run_tool(s.detalle_tarea, self.courses, data, 'redes', 'dhcp', extra=extra, creds=WITH_DRIVE,
                              service=None, drive_service=FakeDrive({}, comments))
        self.assertEqual(with_drive['comentarios_en_tu_entrega'][0]['comentarios'][0]['comentario'], 'Revisa el rango')

    def test_tone(self):
        self.assertEqual(s.instructions_for('normal'), s.INSTRUCTIONS)
        gamberro = s.instructions_for('southpark')
        self.assertIn('CAMBIO DE CHIP', gamberro)
        self.assertIn('nunca se alteran', gamberro)
        with tempfile.TemporaryDirectory() as tmp, patch.object(s, 'DATA', Path(tmp)), \
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop('CLASSROOM_MCP_TONO', None)
            self.assertEqual(s.configured_tone(), 'sarcastico')  # activado por defecto
            (Path(tmp) / 'ajustes.json').write_text('{"tono": "normal"}')
            self.assertEqual(s.instructions_for(s.configured_tone()), s.INSTRUCTIONS)
            os.environ['CLASSROOM_MCP_TONO'] = 'sarcastico'
            self.assertIn('CAMBIO DE CHIP', s.instructions_for(s.configured_tone()))


class LocalMemory(unittest.TestCase):
    courses = [{'name': 'Redes', 'id': 'a'}]

    def setUp(self):
        for name in ('estado.json', 'instantanea.json'):
            (Path(LOCAL.name) / name).unlink(missing_ok=True)

    def test_marks_hide_and_annotate(self):
        data = {'a': [(work('Opcional', '1', day=12), {'state': 'NEW'}), (work('Memoria', '2', day=13), {'state': 'NEW'})]}
        self.assertTrue(run_tool(s.marcar_tarea, self.courses, data, 'redes', 'opcional')['ok'])
        run_tool(s.marcar_tarea, self.courses, data, 'redes', 'memoria', estado='en progreso', nota='falta Wireshark')
        result = run_tool(s.pendientes, self.courses, data)
        self.assertEqual([x['titulo'] for x in result['pendientes']], ['Memoria'])
        self.assertEqual((result['pendientes'][0]['tu_estado'], result['pendientes'][0]['tu_nota']),
                         ('En progreso', 'falta Wireshark'))
        self.assertEqual(result['ocultas_por_ti'], 1)
        self.assertEqual(os.stat(Path(LOCAL.name) / 'estado.json').st_mode & 0o777, 0o600)
        run_tool(s.marcar_tarea, self.courses, data, 'redes', 'opcional', estado='normal')
        self.assertEqual(run_tool(s.pendientes, self.courses, data)['ocultas_por_ti'], 0)
        self.assertIn('error', run_tool(s.marcar_tarea, self.courses, data, 'redes', 'opcional', estado='raro'))

    def test_changes_between_queries(self):
        before = {'a': [(work('P1', '1', day=12, description='v1'), {'state': 'NEW'}),
                        (work('P2', '2', day=13, maxPoints=10), {'state': 'TURNED_IN'}),
                        (work('Retirada', '3'), {'state': 'NEW'})]}
        extra1 = {'avisos': {'a': [{'id': 'n1', 'text': 'Hola'}]}, 'materiales': {'a': [{'id': 'm1', 'title': 'Tema 1'}]}}
        first = run_tool(s.cambios, self.courses, before, extra=extra1)
        self.assertTrue(first['primera_vez'])
        after = {'a': [(work('P1', '1', day=14, description='v2'), {'state': 'NEW'}),
                       (work('P2', '2', day=13, maxPoints=10), {'state': 'RETURNED', 'assignedGrade': 8}),
                       (work('Nueva', '4', day=20), {'state': 'NEW'})]}
        extra2 = {'avisos': {'a': [{'id': 'n1', 'text': 'Hola'}, {'id': 'n2', 'text': 'Examen aplazado'}]},
                  'materiales': {'a': [{'id': 'm1', 'title': 'Tema 1 (v2)'}, {'id': 'm2', 'title': 'Tema 2'}]}}
        result = run_tool(s.cambios, self.courses, after, extra=extra2)
        kinds = sorted(c['tipo'] for c in result['cambios'])
        self.assertEqual(kinds, sorted(['plazo_cambiado', 'enunciado_editado', 'nota_nueva', 'devuelta', 'tarea_nueva',
                                        'tarea_retirada', 'aviso_nuevo', 'material_nuevo', 'material_cambiado']))
        moved = next(c for c in result['cambios'] if c['tipo'] == 'plazo_cambiado')
        self.assertEqual(moved['detalle'], 'jue 12 mar, 11:00 → sáb 14 mar, 11:00')
        self.assertEqual(run_tool(s.cambios, self.courses, after, extra=extra2)['total'], 0)  # nada nuevo
        failed = run_tool(s.cambios, self.courses, {'a': HttpError(500)}, extra=extra2)
        self.assertEqual(failed['total'], 0)  # una clase que falla no se da por vacía


class Infrastructure(unittest.TestCase):
    def test_pagination(self):
        class Request:
            def __init__(self, value):
                self.value = value

            def execute(self, num_retries=0):
                return self.value

        class Resource:
            def list(self, **k):
                return Request({'items': [2]} if k['pageToken'] else {'items': [1], 'nextPageToken': 'n'})

        self.assertEqual(s.all_pages(Resource(), 'list', 'items'), [1, 2])

    def test_cache(self):
        calls = []
        s._cache.clear()
        self.assertEqual(s.cached('k', lambda: calls.append(1) or 'v'), 'v')
        self.assertEqual(s.cached('k', lambda: calls.append(1) or 'otro'), 'v')
        self.assertEqual(len(calls), 1)
        with patch.object(s, 'CACHE_TTL', 0):
            self.assertEqual(s.cached('k', lambda: 'fresco'), 'fresco')
        s._cache.clear()

    def test_calendar_feed(self):
        data = {'a': [(work('Memoria, parte 1; final', '1', day=12, alternateLink='https://c/1'), {'state': 'NEW'}),
                      (work('Hecha', '2', day=5, maxPoints=10), {'state': 'RETURNED', 'assignedGrade': 8}),
                      (work('Antigua', '3', day=1, dueTime={'hours': 1}), {'state': 'NEW'}),
                      (work('Sin fecha', '4'), {'state': 'NEW'})],
                'b': [(work('Título larguísimo ' * 8, '5', day=20), {'state': 'TURNED_IN'})]}
        feed = run_tool(lambda: json.dumps(s.calendar_feed(days_back=8)), Tools.courses, data)
        self.assertTrue(feed.startswith('BEGIN:VCALENDAR\r\n') and feed.endswith('END:VCALENDAR\r\n'))
        self.assertEqual(feed.count('BEGIN:VEVENT'), 3)  # ni la de sin fecha ni la anterior a la ventana
        self.assertNotIn('Antigua', feed)
        self.assertEqual(feed.count('BEGIN:VALARM'), 1)  # solo las pendientes
        self.assertIn('SUMMARY:Entregar [Redes] Memoria\\, parte 1\\; final', feed)
        self.assertIn('DTEND:20260312T100000Z', feed)
        self.assertIn('Nota: 8/10', feed)
        self.assertTrue(all(len(line.encode()) <= 75 for line in feed.split('\r\n')))
        unfolded = feed.replace('\r\n ', '')
        self.assertIn('Título larguísimo ' * 8, unfolded)


    def test_http_secret(self):
        secret = 'x' * 40
        seen = []

        async def app(scope, receive, send):
            seen.append(scope['path'])
            await send({'type': 'http.response.start', 'status': 200, 'headers': []})

        guarded = s.require_secret(app, secret)

        def call(path, headers=()):
            sent = []

            async def send(message):
                sent.append(message)
            asyncio.run(guarded({'type': 'http', 'path': path, 'headers': list(headers)}, None, send))
            return sent[0]['status']

        self.assertEqual(call('/mcp'), 401)
        self.assertEqual(call('/mcp', [(b'authorization', b'Bearer malo')]), 401)
        self.assertEqual(call('/' + 'y' * 40 + '/mcp'), 401)
        self.assertEqual(call('/mcp', [(b'authorization', f'Bearer {secret}'.encode())]), 200)
        self.assertEqual(call('/mcp', [(b'authorization', f'bearer {secret}'.encode())]), 200)  # RFC 7235
        self.assertEqual(call('/mcp', [(b'authorization', f'Basic {secret}'.encode())]), 401)
        self.assertEqual(call('/mcp', [(b'authorization', secret.encode())]), 401)
        self.assertEqual(call(f'/{secret}/mcp'), 200)
        self.assertEqual(call('/healthz'), 200)  # sin secreto ni datos: solo para monitores
        closed = []

        async def ws_send(message):
            closed.append(message)
        asyncio.run(guarded({'type': 'websocket', 'path': f'/{secret}/mcp', 'headers': []}, None, ws_send))
        self.assertEqual(closed, [{'type': 'websocket.close', 'code': 1008}])
        self.assertEqual(seen, ['/mcp', '/mcp', '/mcp'])

    def test_public_host(self):
        for value in ('classroom.ejemplo.es', 'https://classroom.ejemplo.es/', ' Classroom.Ejemplo.es/mcp '):
            self.assertEqual(s.public_host(value), 'classroom.ejemplo.es')
        self.assertEqual(s.public_host('ejemplo.es:8443'), 'ejemplo.es:8443')
        self.assertEqual(s.public_host(''), '')
        with self.assertRaises(SystemExit):
            s.public_host('https://usuario@ejemplo.es')

    def test_env_int(self):
        with patch.dict(os.environ, {'X_TEST': ' 15 '}):
            self.assertEqual(s.env_int('X_TEST', 1), 15)
        with patch.dict(os.environ, {'X_TEST': 'diez'}), self.assertRaises(SystemExit):
            s.env_int('X_TEST', 1)
        self.assertEqual(s.env_int('NO_EXISTE_X', 7), 7)

    def test_forget_clears_cache(self):
        s.cached('k', lambda: 'v')
        s.forget_credentials()
        self.assertEqual(s._cache, {})


class Packaging(unittest.TestCase):
    """Los paquetes de cada plataforma: estructura, manifiestos y ausencia de secretos."""

    @classmethod
    def setUpClass(cls):
        spec_p = importlib.util.spec_from_file_location('empaquetar', str(Path(__file__).resolve().parents[1] / 'empaquetar.py'))
        cls.e = importlib.util.module_from_spec(spec_p)
        spec_p.loader.exec_module(cls.e)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.built = {p.name: p for p in cls.e.build(Path(cls.tmp.name))}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def read(self, package, name):
        import zipfile
        prefix = next(p for f, _, p in self.e.PACKAGES if f == package)
        with zipfile.ZipFile(self.built[package]) as archive:
            return json.loads(archive.read(prefix + name))

    def test_every_package_passes_verification(self):
        self.assertEqual(len(self.built), 5)
        for path in self.built.values():
            self.assertEqual(self.e.verify(path), [], path.name)

    def test_manifests_use_each_clients_root_variable(self):
        codex = self.read('classroom-mcp-chatgpt-codex.zip', '.codex-plugin/plugin.json')
        self.assertEqual(codex['mcpServers'], './.mcp.json')
        self.assertLessEqual(len(codex['interface']['shortDescription']), 30)
        self.assertIn('${PLUGIN_ROOT}', self.read('classroom-mcp-chatgpt-codex.zip', '.mcp.json')['mcpServers']['classroom']['args'])
        self.assertEqual(self.read('classroom-mcp-claude-code.zip', '.mcp.json')['mcpServers']['classroom']['args'],
                         ['${CLAUDE_PLUGIN_ROOT}/bin/classroom-mcp'])
        self.assertIn('${extensionPath}', self.read('classroom-mcp-gemini-cli.zip', 'gemini-extension.json')['mcpServers']['classroom']['args'][0])
        self.assertIn('${PLUGIN_ROOT}', self.read('classroom-mcp-antigravity.zip', 'mcp_config.json')['mcpServers']['classroom']['args'][0])
        mcpb = self.read('classroom-mcp.mcpb', 'manifest.json')
        self.assertEqual((mcpb['manifest_version'], mcpb['server']['type']), ('0.4', 'uv'))
        self.assertEqual({t['name'] for t in mcpb['tools']},
                         {'listar_clases', 'pendientes', 'novedades', 'avisos', 'listar_tareas', 'detalle_tarea',
                          'materiales', 'buscar', 'notas', 'hoy', 'asignatura', 'leer_adjunto', 'cambios',
                          'marcar_tarea'})

    def test_versions_match_pyproject(self):
        pyproject = (Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text()
        self.assertIn(f'version = "{self.e.METADATA["version"]}"', pyproject)

    def test_verify_catches_secrets_and_missing_manifest(self):
        import zipfile
        bad = Path(self.tmp.name) / 'classroom-mcp-chatgpt-codex.zip'
        with zipfile.ZipFile(bad, 'w') as archive:
            archive.writestr('Classroom_MCP/server.py', 'x')
            archive.writestr('Classroom_MCP/token.json', '{"refresh_token": "x"}')
        problems = ' '.join(self.e.verify(bad))
        for expected in ('falta .codex-plugin/plugin.json', 'archivo prohibido', 'posible secreto'):
            self.assertIn(expected, problems)
        self.built = {p.name: p for p in self.e.build(Path(self.tmp.name))}  # restaurar


if __name__ == '__main__':
    unittest.main()
