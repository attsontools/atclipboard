"""Run with Python 3 and a built atclipboard-service binary on macOS."""
import ctypes
import json
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time


def activation_policy(pid):
    ctypes.CDLL('/System/Library/Frameworks/AppKit.framework/AppKit')
    objc = ctypes.CDLL('/usr/lib/libobjc.A.dylib')
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    address = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
    lookup = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)(address)
    app = lookup(objc.objc_getClass(b'NSRunningApplication'),
                 objc.sel_registerName(b'runningApplicationWithProcessIdentifier:'), pid)
    assert app, 'Service is missing from NSRunningApplication'
    read = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(address)
    return read(app, objc.sel_registerName(b'activationPolicy'))


def run(binary):
    with tempfile.TemporaryDirectory(prefix='atclipboard-background-test-') as directory:
        data = Path(directory)
        (data / 'assets').mkdir()
        (data / 'clipboard-takeover-capability-v1').write_text('1\n')
        database = data / 'clipboard_history.sqlite3'
        with sqlite3.connect(database) as connection:
            connection.executescript('''
                CREATE TABLE clipboard_items (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, preview TEXT NOT NULL,
                    content_text TEXT NOT NULL, asset_path TEXT, file_paths_json TEXT NOT NULL,
                    content_hash TEXT NOT NULL UNIQUE, is_pinned INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL, last_copied_at TEXT
                );
                CREATE TABLE clipboard_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO clipboard_settings VALUES ('capture_enabled', '0');
                INSERT INTO clipboard_settings VALUES ('retention_limit', '500');
                INSERT INTO clipboard_settings VALUES ('shortcut', 'CommandOrControl+Alt+Shift+F19');
            ''')
        endpoint_path = data / 'service.endpoint.json'
        with (data / 'stderr.log').open('w+') as stderr:
            process = subprocess.Popen([str(binary), '--endpoint', str(endpoint_path),
                                        '--data-directory', str(data)],
                                       stdout=subprocess.DEVNULL, stderr=stderr)
            try:
                deadline = time.monotonic() + 15
                while not endpoint_path.exists() and time.monotonic() < deadline:
                    if process.poll() is not None:
                        stderr.seek(0)
                        raise AssertionError(stderr.read())
                    time.sleep(0.02)
                endpoint = json.loads(endpoint_path.read_text())
                with socket.create_connection(('127.0.0.1', endpoint['port']), timeout=8) as client:
                    with client.makefile('rwb') as stream:
                        def exchange(request):
                            stream.write((json.dumps(request) + '\n').encode())
                            stream.flush()
                            while True:
                                reply = json.loads(stream.readline())
                                if reply.get('requestId') == request['requestId']:
                                    return reply
                        handshake = exchange(dict(
                            kind='request', protocolVersion=1, appId='com.attson.clipboard',
                            clientId='isolated-background-test', requestId='handshake',
                            hostApi='2.0.0', dataApi='1.0.0', serviceApi='1.0.0',
                            dataDirectory=str(data), token=endpoint['token']))
                        assert handshake['kind'] == 'handshake', handshake
                        settings = exchange(dict(kind='request', requestId='settings',
                                                 method='clipboard.settings.get', params={}))
                        assert settings['kind'] == 'response', settings
                        settings = settings['result']
                        assert settings['captureEnabled'] is False, settings
                        assert settings['shortcutRegistered'] is True, settings
                        policy = activation_policy(process.pid)
                        print(json.dumps(dict(activationPolicy=policy,
                                              shortcutRegistered=True,
                                              clipboardCaptureEnabled=False)), flush=True)
                        assert policy == 2, 'Background service must use Prohibited activation policy'
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()


if __name__ == '__main__':
    if sys.platform != 'darwin':
        raise SystemExit('This check requires macOS')
    run(Path(sys.argv[1]).resolve(strict=True))
