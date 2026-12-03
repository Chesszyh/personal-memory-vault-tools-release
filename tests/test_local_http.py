"""Exercise browser request boundaries against both live loopback servers."""
import http.client
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from personal_vault.memory_review import create_memory_review_server
from personal_vault.memory_store import scan_memory_candidates
from personal_vault.reader import create_reader_server
from tests.test_reader import ReaderFixture


class LocalHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.vault = Path(self.temporary.name)
        fixture = ReaderFixture(self.vault)
        scan_memory_candidates(vault_root=self.vault, snapshot_id=2)
        self.servers = [create_reader_server(fixture.database_path, self.vault),
                        create_memory_review_server(self.vault)]
        for server in self.servers:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 5)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

    def request(self, server, method, path, headers=(), body=b'{}', content_type='application/json'):
        host, port = server.server_address
        with closing(http.client.HTTPConnection(host, port, timeout=5)) as connection:
            connection.putrequest(method, path, skip_host=True)
            for key, value in headers:
                connection.putheader(key, value)
            connection.putheader('Content-Length', str(len(body)))
            connection.putheader('Content-Type', content_type)
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    def test_rejects_untrusted_hosts_origins_and_cross_site_requests(self):
        for server in self.servers:
            authority = f'127.0.0.1:{server.server_port}'
            origin = f'http://{authority}'
            cases = [[], [('Host', 'rebind.invalid')], [('Host', '127.0.0.1:1')],
                     [('Host', authority), ('Host', authority)],
                     [('Host', authority), ('Origin', 'https://untrusted.invalid')],
                     [('Host', authority), ('Origin', 'null')],
                     [('Host', authority), ('Origin', origin + '/forged')],
                     [('Host', authority), ('Origin', origin), ('Origin', origin)],
                     [('Host', authority), ('Sec-Fetch-Site', 'cross-site')]]
            for method in ('GET', 'POST', 'OPTIONS'):
                for headers in cases:
                    with self.subTest(server=server.server_port, method=method, headers=headers):
                        status, response_headers, body = self.request(server, method, '/', headers)
                        self.assertEqual(status, 403)
                        self.assertEqual(json.loads(body)['error']['code'], 'untrusted_request')
                        self.assertNotIn('Access-Control-Allow-Origin', response_headers)
                        self.assertNotIn(str(self.vault).encode(), body)

    def test_same_origin_and_command_line_requests_work(self):
        for server in self.servers:
            for hostname in ('127.0.0.1', 'localhost'):
                authority = f'{hostname}:{server.server_port}'
                for headers in ([('Host', authority)],
                                [('Host', authority), ('Origin', f'http://{authority}'),
                                 ('Sec-Fetch-Site', 'same-origin')]):
                    with self.subTest(host=authority, headers=headers):
                        self.assertEqual(self.request(server, 'GET', '/', headers)[0], 200)
        review = self.servers[1]
        host = f'127.0.0.1:{review.server_port}'
        with patch.object(review.RequestHandlerClass.review_repository, 'rebuild', return_value={'ok': True}) as rebuild:
            status, _, _ = self.request(review, 'POST', '/api/rebuild',
                                        [('Host', host), ('Origin', f'http://{host}')])
            self.assertEqual(status, 200)
            rebuild.assert_called_once()

    def test_rejected_writes_do_not_reach_repositories(self):
        reader, review = self.servers
        with patch('personal_vault.reader.AnnotationStore') as annotations, patch.object(
            review.RequestHandlerClass.review_repository, 'decide'
        ) as decide, patch.object(review.RequestHandlerClass.review_repository, 'edit') as edit, patch.object(
            review.RequestHandlerClass.review_repository, 'rebuild'
        ) as rebuild:
            for server, paths in ((reader, ('/api/bookmarks', '/api/feedback', '/api/position', '/api/project-label')),
                                  (review, ('/api/decisions', '/api/candidates/memc_00000000000000000000000000000000/edit', '/api/rebuild'))):
                for path in paths:
                    with self.subTest(path=path):
                        status, _, _ = self.request(server, 'POST', path,
                            [('Host', f'127.0.0.1:{server.server_port}'), ('Origin', 'https://untrusted.invalid')])
                        self.assertEqual(status, 403)
            for operation in (annotations, decide, edit, rebuild):
                operation.assert_not_called()

    def test_browser_form_payloads_and_preflights_cannot_write(self):
        reader, review = self.servers
        for server, path in ((reader, '/api/bookmarks'), (review, '/api/rebuild')):
            headers = [('Host', f'127.0.0.1:{server.server_port}')]
            for content_type in ('text/plain', 'application/x-www-form-urlencoded', 'multipart/form-data'):
                with self.subTest(path=path, content_type=content_type):
                    status, response_headers, _ = self.request(server, 'POST', path, headers, content_type=content_type)
                    self.assertIn(status, (400, 415))
                    self.assertEqual(response_headers['Connection'], 'close')
            status, response_headers, _ = self.request(server, 'OPTIONS', path, headers + [
                ('Origin', 'https://untrusted.invalid'), ('Access-Control-Request-Method', 'POST'),
                ('Access-Control-Request-Headers', 'content-type')])
            self.assertEqual(status, 403)
            self.assertNotIn('Access-Control-Allow-Origin', response_headers)

    def test_unexpected_errors_do_not_expose_source_text_or_paths(self):
        reader, review = self.servers
        for server, repository, method, path in (
            (reader, reader.RequestHandlerClass.reader_repository, 'list_snapshots', '/api/snapshots'),
            (review, review.RequestHandlerClass.review_repository, 'list_batches', '/api/batches')):
            secret = 'private synthetic message ' + str(self.vault)
            with patch.object(repository, method, side_effect=RuntimeError(secret)):
                status, _, body = self.request(server, 'GET', path, [('Host', f'127.0.0.1:{server.server_port}')])
            self.assertEqual(status, 500)
            self.assertNotIn(secret.encode(), body)
            self.assertNotIn(str(self.vault).encode(), body)

    def test_reader_writes_report_invalid_input_and_unexpected_database_errors(self):
        reader = self.servers[0]
        headers = [('Host', f'127.0.0.1:{reader.server_port}')]
        path = '/api/bookmarks'
        status, _, body = self.request(reader, 'POST', path, headers, body=b'{"source_id":[]}')
        self.assertEqual(status, 400)
        self.assertIn('source_id', json.loads(body)['error']['message'])

        repository = reader.RequestHandlerClass.reader_repository
        secret = 'synthetic database error ' + str(self.vault)
        with patch.object(repository, 'citation', side_effect=sqlite3.OperationalError(secret)):
            status, _, body = self.request(reader, 'POST', path, headers, body=b'{"source_id":1}')
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body)['error']['code'], 'internal_error')
        self.assertNotIn(secret.encode(), body)

    def test_default_http_port_uses_browser_origin_serialization(self):
        for server in self.servers:
            with patch.object(server, 'server_port', 80):
                for hostname in ('127.0.0.1', 'localhost'):
                    for authority in (hostname, hostname + ':80'):
                        self.assertEqual(self.request(server, 'GET', '/', [
                            ('Host', authority), ('Origin', 'http://' + hostname)])[0], 200)


    def test_network_destination_hosts_keep_the_same_origin_boundary(self):
        import io
        from email.message import Message
        from http.server import BaseHTTPRequestHandler
        from types import SimpleNamespace
        from unittest.mock import Mock
        from personal_vault.local_http import LocalRequestHandler

        for host, origin, expected in (
            ('192.0.2.10:8779', 'http://192.0.2.10:8779', True),
            ('192.0.2.11:8779', 'http://192.0.2.11:8779', False),
            ('rebind.invalid:8779', 'http://rebind.invalid:8779', False),
            ('192.0.2.10:8779', 'http://untrusted.invalid', False),
            ('192.0.2.10:8779', 'null', False),
        ):
            with self.subTest(host=host, origin=origin):
                handler = object.__new__(LocalRequestHandler)
                handler.server = SimpleNamespace(server_port=8779)
                handler.connection = Mock()
                handler.connection.getsockname.return_value = ('192.0.2.10', 8779)
                handler.headers = Message()
                handler.headers['Host'] = host
                handler.headers['Origin'] = origin
                handler.headers['Sec-Fetch-Site'] = 'same-origin'
                handler.send_response = Mock()
                handler._security_headers = Mock()
                handler.send_header = Mock()
                handler.end_headers = Mock()
                handler.wfile = io.BytesIO()
                with patch.object(BaseHTTPRequestHandler, 'parse_request', return_value=True):
                    self.assertEqual(handler.parse_request(), expected)
                if not expected:
                    handler.send_response.assert_called_once_with(403)
