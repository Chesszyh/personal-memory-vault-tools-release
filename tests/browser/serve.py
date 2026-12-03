"""Synthetic reader used by browser regression tests; never opens a personal vault."""
import json
from datetime import datetime
from pathlib import Path
import signal
import sqlite3
import tempfile
import threading

from personal_vault.reader import create_reader_server
from tests.test_reader import ReaderFixture
from tests.collection_fixture import add_collections
from tests.test_activities import native_fixture
from personal_vault.activities import export_cuh, import_cuh


def main():
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    with tempfile.TemporaryDirectory(prefix='pmv-browser-vault-') as temporary:
        root = Path(temporary).resolve() / 'vault'
        fixture = ReaderFixture(root)
        add_collections(fixture)
        with sqlite3.connect(fixture.database_path) as db:
            db.execute("UPDATE conversation_versions SET update_time=?,raw_json=json_set(raw_json,'$.conversation_template_id','g-p-synthetic') WHERE conversation_identity_id=1",(datetime.fromisoformat('2026-10-23T12:00:00+00:00').timestamp(),))
            db.execute('UPDATE search_documents SET content=? WHERE message_version_id=4',
                       ('Synthetic long paragraph.\n\n' * 200,))
        native = root.parent / 'cuh'
        native_fixture(native)
        bundle = root.parent / 'activity-bundle'
        export_cuh(cuh_root=native, destination=bundle, identity_scope='fixture',
                   device_id='synthetic-device', snapshot_id='synthetic-day')
        import_cuh(bundle=bundle, vault_root=root)
        server = create_reader_server(fixture.database_path, root, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        print(json.dumps({'url': f'http://127.0.0.1:{server.server_port}'}), flush=True)
        try:
            stop.wait()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)


if __name__ == '__main__':
    main()
