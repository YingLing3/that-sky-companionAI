"""Exercise the real routing and consent logic without starting a server."""
import ast
import io
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit, parse_qs


APP = Path(__file__).resolve().parents[1] / 'app'


def _load(rel, names, env):
    file = APP / rel
    nodes = []
    for node in ast.parse(file.read_text(encoding='utf-8')).body:
        if getattr(node, 'name', None) in names or (
            isinstance(node, ast.Assign) and any(getattr(t, 'id', None) in names for t in node.targets)
        ):
            nodes.append(node)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(file), 'exec'), env)
    return env


class RiskRoutes(unittest.TestCase):
    def setUp(self):
        self.config = {}
        paths = SimpleNamespace(config=lambda: dict(self.config), save_config=self.config.update)
        wz = _load('launcher/wizard.py', {'RISK_VERSION', 'RISK_TEXT', 'RISK_REQUIRED', 'DOWNLOAD_GUIDE',
                   '_cfg', 'consent_ok', 'accept_consent', 'finish', 'LOCK'},
                   dict(xg_paths=paths, time=time, threading=threading))
        wz.update(onboarding_status=Mock(side_effect=AssertionError('unexpected resource access')))
        self.wizard = SimpleNamespace(**{k: v for k, v in wz.items() if not k.startswith('_')})
        env = _load('bot/control_api.py', {'Handler', 'consent_ok', '_retired_resource_route',
                    '_retired_resource_reply'}, dict(BaseHTTPRequestHandler=BaseHTTPRequestHandler,
                    Path=Path, json=json, time=time, urlsplit=urlsplit, parse_qs=parse_qs,
                    wizard=self.wizard, WEB=APP / 'web'))
        self.handler = env['Handler']

    def request(self, method, path, payload=None, *, authed=True, same_origin=True):
        handler = object.__new__(self.handler)
        handler.path = path
        handler.server = SimpleNamespace(server_address=('fixture', 1234))
        raw = json.dumps(payload or {}).encode()
        handler.headers = {'Content-Length': str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        handler.authed = lambda: authed
        handler.same_origin = lambda: same_origin
        handler.reply = lambda status, obj, *_: (status, obj)
        handler.redirect = lambda location, *_: (302, location)
        handler.reply_file = lambda file, *_: (200, file.name)
        return getattr(handler, 'do_' + method)()

    def test_first_run_reaches_embedded_risk_page(self):
        self.assertEqual(self.request('GET', '/'), (302, '/wizard'))
        self.assertEqual(self.request('GET', '/wizard'), (200, 'wizard.html'))

    def test_no_implicit_or_unauthenticated_acknowledgement(self):
        self.assertEqual(self.request('POST', '/api/consent', {'accepted': True}, authed=False)[0], 403)
        self.assertEqual(self.request('POST', '/api/consent', {'accepted': True}, same_origin=False)[0], 403)
        self.assertEqual(self.request('POST', '/api/consent', {'accepted': 'true'})[0], 400)
        self.assertFalse(self.config)
        self.assertEqual(self.request('POST', '/api/consent', {'accepted': True})[0], 200)
        self.assertTrue(self.wizard.consent_ok())
        self.assertIn('不得使用主号', self.config['consent']['text'])

    def test_previous_explicit_acknowledgement_is_not_overwritten(self):
        self.config['consent'] = {'accepted': True, 'version': 1, 'at': 'original'}
        self.assertEqual(self.request('POST', '/api/consent', {'accepted': True}), (200, {'ok': True, 'already': True}))
        self.assertEqual(self.config['consent']['at'], 'original')

    def test_no_start_restart_download_or_finish_before_risk(self):
        for path in ('/xiaoguang/start', '/go', '/restart', '/api/wizard/finish', '/api/wizard/starter/plan'):
            with self.subTest(path=path):
                code, body = self.request('POST', path)
                self.assertEqual((code, body['code']), (409, 'risk_required'))
        self.assertEqual(self.wizard.finish()['code'], 'risk_required')

    def test_obsolete_routes_do_not_dispatch(self):
        for method, path in [('GET', '/xiaoguang/api/capture/status'), ('GET', '/api/wizard/task'),
                             ('POST', '/api/wizard/mumu'), ('POST', '/api/wizard/apk/pull'),
                             ('POST', '/api/wizard/data/start'), ('POST', '/api/wizard/props/start'),
                             ('POST', '/api/wizard/catalog/start'), ('POST', '/api/wizard/capture/start'),
                             ('POST', '/api/wizard/cleanup/purge')]:
            with self.subTest(path=path):
                code, body = self.request(method, path)
                self.assertEqual((code, body['code']), (410, 'resource_retired'))
                self.assertIn('已停用', body['message'])


if __name__ == '__main__':
    unittest.main()
