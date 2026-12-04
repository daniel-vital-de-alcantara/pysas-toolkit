from pathlib import Path
import ctypes
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.request import Request, urlopen
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from windows_app import AutoClick, MouseEvent, app_id
from pysas_ui import LocalServer


@contextlib.contextmanager
def browser_test_workspace():
    """Chrome child processes can release profile files just after its parent exits."""
    temp = tempfile.TemporaryDirectory()
    try:
        yield temp.name
    finally:
        deadline = time.monotonic() + 10
        while True:
            try:
                temp.cleanup()
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.1)


class LifecycleTests(unittest.TestCase):
    def test_workspace_identity_is_stable_and_distinct(self):
        self.assertEqual(app_id(ROOT), app_id(ROOT / '.'))
        self.assertNotEqual(app_id(ROOT), app_id(ROOT / 'another version'))
        self.assertTrue(app_id(ROOT).startswith('PySAS.Workbench.'))

    def test_close_stops_watcher_and_waits_for_active_jobs(self):
        source_busy,source_checked=threading.Event(),threading.Event();source_busy.set()
        def sources_working():source_checked.set();return source_busy.is_set()
        app = SimpleNamespace(lock=threading.RLock(), processes={'watcher': object(), 'job': object()},
                              commands={'watcher': {'action': 'watch'}, 'job': {'action': 'run'}}, stop=Mock(),
                              metadata_jobs=SimpleNamespace(working=lambda:False),stream_jobs=SimpleNamespace(working=sources_working))
        server = SimpleNamespace(app=app, shutdown=Mock())
        thread = threading.Thread(target=LocalServer.request_close, args=(server,))
        thread.start()
        try:
            deadline = time.monotonic() + 2
            while not app.stop.called and time.monotonic() < deadline: time.sleep(.01)
            app.stop.assert_called_once_with('watcher')
            self.assertTrue(app.closing)
            server.shutdown.assert_not_called()
            app.processes.clear()
            self.assertTrue(source_checked.wait(1))
            server.shutdown.assert_not_called()
        finally:
            app.processes.clear()
            source_busy.clear()
            thread.join(3)
        server.shutdown.assert_called_once()
        LocalServer.request_close(server)
        server.shutdown.assert_called_once()


class AutoClickTests(unittest.TestCase):
    def setUp(self):
        self.user = Mock()
        self.clicker = AutoClick(Mock(pid=55, poll=Mock(return_value=None)))
        self.now, self.position, self.activity = 10, (-120, 420), 300
        self.user.GetForegroundWindow.return_value = 10
        self.user.GetAncestor.return_value = 10
        self.user.WindowFromPhysicalPoint.return_value = 11
        self.user.GetAsyncKeyState.return_value = 0
        self.user.GetSystemMetrics.return_value = 0
        self.user.GetPhysicalCursorPos.side_effect = self.read_cursor
        self.user.GetLastInputInfo.side_effect = self.read_activity
        self.user.GetWindowThreadProcessId.side_effect = self.read_owner
        self.user.SendInput.return_value = 2
        for name, value in (('_mouse_api', lambda: self.user), ('time', SimpleNamespace(monotonic=lambda: self.now))):
            mocked = patch('windows_app.' + name, value)
            mocked.start()
            self.addCleanup(mocked.stop)

    def read_cursor(self, point):
        point._obj.x, point._obj.y = self.position
        return 1

    def read_activity(self, info):
        info._obj.dwTime = self.activity
        return 1

    def read_owner(self, hwnd, owner):
        owner._obj.value = 55 if hwnd == 10 else 56
        return 1

    def test_sends_a_single_native_press_and_release_for_a_valid_hover(self):
        ticket = self.clicker.prepare()
        self.assertTrue(self.clicker.click(ticket))
        count, events, size = self.user.SendInput.call_args.args
        self.assertEqual((count, size), (2, ctypes.sizeof(MouseEvent)))
        self.assertEqual([(e.type, e.mi.dx, e.mi.dy, e.mi.dwFlags) for e in events], [(0, 0, 0, 2), (0, 0, 0, 4)])
        self.assertFalse(self.clicker.click(ticket))
        self.assertFalse(self.clicker.click(self.clicker.prepare()))
        self.now += 5
        self.user.GetSystemMetrics.return_value = 1
        self.assertTrue(self.clicker.click(self.clicker.prepare()))
        self.assertEqual([e.mi.dwFlags for e in self.user.SendInput.call_args.args[1]], [8, 16])

    def test_rejects_stale_clicks_and_checks_focus_position_and_intervening_input(self):
        ticket = self.clicker.prepare()
        self.user.GetForegroundWindow.return_value = 20
        self.assertFalse(self.clicker.click(ticket))
        self.assertIsNone(self.clicker.prepare())
        self.user.GetForegroundWindow.return_value = 10
        ticket = self.clicker.prepare()
        self.position = (-121, 420)
        self.assertFalse(self.clicker.click(ticket))
        ticket = self.clicker.prepare()
        self.activity += 1
        self.assertFalse(self.clicker.click(ticket))
        ticket = self.clicker.prepare()
        self.user.GetAncestor.return_value = 20
        self.assertFalse(self.clicker.click(ticket))
        self.user.GetAncestor.return_value = 10
        ticket = self.clicker.prepare()
        self.now += 2
        self.assertFalse(self.clicker.click(ticket))
        self.user.GetAsyncKeyState.return_value = -32768
        self.assertIsNone(self.clicker.prepare())
        self.user.SendInput.assert_not_called()


@unittest.skipUnless(sys.platform == 'win32', 'Windows window and pythonw integration')
class WindowsTests(unittest.TestCase):
    def test_real_window_has_pysas_identity_and_icon(self):
        from ctypes import wintypes as W
        from windows_app import brand_window, window_property, process_windows
        import os
        user = ctypes.WinDLL('user32', use_last_error=True)
        user.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE, ctypes.c_void_p]
        user.CreateWindowExW.restype = W.HWND
        user.DestroyWindow.argtypes = [W.HWND]
        user.SendMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        user.SendMessageW.restype = W.LPARAM
        hwnd = user.CreateWindowExW(0, 'STATIC', 'PySAS regression window', 0x10cf0000, 0, 0, 200, 100, None, None, None, None)
        self.assertTrue(hwnd)
        try:
            self.assertIn(hwnd, process_windows(os.getpid()))
            brand_window(hwnd, ROOT, ROOT / 'ui/icon.ico')
            self.assertEqual(window_property(hwnd, 5), app_id(ROOT))
            self.assertTrue(user.SendMessageW(hwnd, 0x7f, 0, 0))
            self.assertTrue(user.SendMessageW(hwnd, 0x7f, 1, 0))
        finally:
            user.DestroyWindow(hwnd)

    @unittest.skipUnless(os.environ.get('GITHUB_ACTIONS') == 'true', 'Native clicks use the isolated CI desktop')
    def test_native_click_reaches_its_foreground_window(self):
        from ctypes import wintypes as W
        from windows_app import _mouse_api

        user = _mouse_api()
        user.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE, ctypes.c_void_p]
        user.CreateWindowExW.restype = W.HWND
        user.DestroyWindow.argtypes = [W.HWND]
        user.SetForegroundWindow.argtypes = [W.HWND]
        user.SetPhysicalCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        user.PeekMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT]
        self.assertEqual(ctypes.sizeof(MouseEvent), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
        position = W.POINT()
        self.assertTrue(user.GetPhysicalCursorPos(ctypes.byref(position)))
        hwnd = user.CreateWindowExW(8, 'BUTTON', 'PySAS input test', 0x90000000, 40, 40, 100, 100,
                                    None, None, None, None)
        self.assertTrue(hwnd)
        try:
            user.SetForegroundWindow(hwnd)
            if user.GetForegroundWindow() != hwnd:
                self.skipTest('The CI desktop did not give the test window focus')
            self.assertTrue(user.SetPhysicalCursorPos(80, 80))
            time.sleep(.1)
            clicker = AutoClick(Mock(pid=os.getpid(), poll=Mock(return_value=None)))
            ticket = clicker.prepare()
            self.assertIsNotNone(ticket)
            self.assertTrue(clicker.click(ticket))
            events, message = [], W.MSG()
            deadline = time.monotonic() + 2
            while len(events) < 2 and time.monotonic() < deadline:
                if user.PeekMessageW(ctypes.byref(message), hwnd, 0x0201, 0x0202, 1):
                    events.append(message.message)
                else:
                    time.sleep(.01)
            self.assertEqual(events, [0x0201, 0x0202])  # WM_LBUTTONDOWN, WM_LBUTTONUP
        finally:
            user.DestroyWindow(hwnd)
            user.SetPhysicalCursorPos(position.x, position.y)

    def test_pythonw_server_starts_without_console_and_quits(self):
        self.run_hidden_server(['--no-browser'])

    def test_real_browser_window_starts_and_closes_with_hidden_server(self):
        from ui_support import app_browser_candidates
        if not app_browser_candidates():
            self.skipTest('Edge/Chrome not installed')
        self.run_hidden_server([])

    def test_hidden_server_launches_sas_worker_and_cscript_in_real_hidden_console(self):
        self.run_hidden_server(['--no-browser'], worker_probe=True)

    def run_hidden_server(self, options, worker_probe=False):
        pythonw = Path(sys.executable).with_name('pythonw.exe')
        with browser_test_workspace() as folder:
            root = Path(folder)
            shutil.copy2(ROOT / 'pysas.py', root / 'pysas.py')
            if worker_probe:
                (root / 'job.sas').write_text('data test; run;')
                (root / 'project.egp').touch()
                # Exercise the production execute_eg Popen and a real cscript.exe.
                # Only replace the SAS COM script, unavailable on hosted CI.
                fixture = ROOT / 'tests' / 'fixtures' / 'console_probe_engine.py'
                with (root / 'pysas.py').open('a', encoding='utf-8') as output:
                    output.write("\n" + fixture.read_text(encoding='utf-8'))
            ready = root / 'ready'
            process = subprocess.Popen([str(pythonw), str(ROOT / 'pysas_ui.py'), '--workspace', str(root),
                                        '--ready-file', str(ready), *options], creationflags=subprocess.DETACHED_PROCESS)
            try:
                deadline = time.monotonic() + 50
                while not ready.exists() and process.poll() is None and time.monotonic() < deadline: time.sleep(.1)
                log = root / '.pysas-ui/launcher.log'
                self.assertTrue(ready.exists(), log.read_text() if log.exists() else 'No startup log')
                if not options:
                    from windows_app import process_windows, window_property
                    identities = []
                    for hwnd in process_windows(None):
                        try:
                            identities.append(window_property(hwnd, 5))
                        except OSError:
                            pass
                    self.assertIn(app_id(root), identities, log.read_text())
                url = ready.read_text()
                with urlopen(url + '/api/state', timeout=5) as response:
                    state = json.load(response)
                self.assertEqual(state['graph_auto_click'], not options)
                if worker_probe:
                    headers = {'Content-Type': 'application/json', 'X-PySAS-Token': state['token']}
                    request = Request(url + '/api/launch', data=json.dumps({'action': 'run', 'program': 'job.sas', 'template': 'project.egp'}).encode(), headers=headers)
                    with urlopen(request, timeout=10) as response:
                        identifier = json.load(response)['id']
                    deadline = time.monotonic() + 25
                    while time.monotonic() < deadline:
                        with urlopen(url + '/api/state', timeout=5) as response:
                            state = json.load(response)
                        item = next(c for c in state['commands'] if c['id'] == identifier)
                        if item['status'] != 'RUNNING':
                            break
                        time.sleep(.1)
                    console = (root / 'tasks/.workbench' / (identifier + '.txt')).read_text(encoding='utf-8')
                    self.assertEqual(item['status'], 'SUCCESS', console)
                    self.assertTrue(item['runtime']['console'])
                    probe = json.loads((root / 'console-probe.json').read_text())
                    self.assertTrue(probe['console_window'])
                    self.assertFalse(probe['visible'])
                    self.assertTrue(probe['console_input'])
                    self.assertGreaterEqual(probe['console_processes'], 2, probe)
                    self.assertTrue(any('cscript.exe' in name.lower() for name in probe['process_images']), probe)
                req = Request(url + '/api/quit', data=b'{}', headers={'Content-Type': 'application/json', 'X-PySAS-Token': state['token']})
                with urlopen(req, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                self.assertEqual(process.wait(timeout=20), 0)
            finally:
                if process.poll() is None:
                    process.kill(); process.wait()


if __name__ == '__main__': unittest.main()
