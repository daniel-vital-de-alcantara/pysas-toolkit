from __future__ import annotations
import contextlib
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pysas_ui as ui
import pysas
import ui_worker as worker


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        shutil.copy2(ROOT / "pysas.py", self.root / "pysas.py")
        self.app = ui.Workbench(self.root)

    def tearDown(self):
        deadline = time.time() + 5
        while self.app.processes and time.time() < deadline:
            time.sleep(.05)
        self.temp.cleanup()

    def wait_command(self, identifier):
        deadline = time.time() + 10
        while identifier in self.app.processes and time.time() < deadline:
            time.sleep(.05)
        self.assertNotIn(identifier, self.app.processes)
        return self.app.commands[identifier]

    def test_bundle_commands_execute_original_engine(self):
        (self.root / "example.sas").write_text("data demo; x=1; run;\n")
        result = self.app.launch({"action": "bundle-pack"})
        item = self.wait_command(result["id"])
        self.assertEqual(item["status"], "SUCCESS")
        self.assertGreater(item["elapsed"], 0)
        self.assertTrue((self.root / "codebase.sasbundle.txt").exists())
        result = self.app.launch({"action": "bundle-verify"})
        self.assertEqual(self.wait_command(result["id"])["status"], "SUCCESS")
        (self.root / "example.sas").write_text("changed")
        result = self.app.launch({"action": "bundle-unpack"})
        self.assertEqual(self.wait_command(result["id"])["status"], "SUCCESS")
        self.assertIn("data demo", (self.root / "example.sas").read_text())
        self.assertTrue(list((self.root / "_codebase_backups").rglob("example.sas")))
        restored = ui.Workbench(self.root)
        self.assertEqual(len(restored.commands), 3)

    def test_saved_external_code_folders_and_bundle_round_trip(self):
        with tempfile.TemporaryDirectory(prefix="code folder ") as folder:
            code = Path(folder).resolve()
            (code / "job.sas").write_text("data external; run;\n")
            (self.root / "workspace.sas").write_text("data workspace; run;\n")
            settings = self.app.update_bundle_paths({"path": str(code)})
            self.assertEqual(settings["paths"], [str(code)])
            self.app.update_bundle_paths({"path": str(code)})
            self.assertEqual(len(self.app.bundle_settings()["paths"]), 1)
            for action in ("bundle-pack", "bundle-verify"):
                item = self.wait_command(self.app.launch({"action": action, "code_root": str(code)})["id"])
                self.assertEqual(item["status"], "SUCCESS")
                self.assertEqual(item["code_root"], str(code))
            bundle = (code / "codebase.sasbundle.txt").read_text()
            self.assertIn("job.sas", bundle)
            self.assertNotIn("workspace.sas", bundle)
            self.assertFalse((self.root / "codebase.sasbundle.txt").exists())
            (code / "job.sas").write_text("changed")
            item = self.wait_command(self.app.launch({"action": "bundle-unpack", "code_root": str(code)})["id"])
            self.assertEqual(item["status"], "SUCCESS")
            self.assertIn("data external", (code / "job.sas").read_text())
            self.assertTrue(list((code / "_codebase_backups").rglob("job.sas")))
            restored = ui.Workbench(self.root)
            self.assertEqual(restored.bundle_settings()["last"], str(code))
            self.assertEqual(restored.bundle_settings()["paths"], [str(code)])
            restored.update_bundle_paths({"operation": "remove", "path": str(code)})
            self.assertEqual(restored.bundle_settings()["paths"], [])
            self.assertTrue((code / "job.sas").exists())

    def test_invalid_code_folder_and_output_escape(self):
        with self.assertRaisesRegex(ValueError, "does not exist"):
            self.app.update_bundle_paths({"path": "missing-folder"})
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                self.app.arguments({"action": "bundle-pack", "code_root": folder, "output": "../escape.txt"})

    def test_single_file_cli_accepts_root_without_ui_modules(self):
        code = self.root / "code"
        code.mkdir()
        (code / "standalone.sas").write_text("proc print; run;")
        for action in ("pack", "verify", "unpack"):
            result = subprocess.run([sys.executable, str(self.root / "pysas.py"), "bundle", action, "--root", str(code)], cwd=self.root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((code / "codebase.sasbundle.txt").exists())

    def test_bundle_target_rejects_escape(self):
        engine = worker.load_engine(self.root / "pysas.py")
        with self.assertRaises(ValueError):
            engine.bundle_target(self.root, "../elsewhere.sas")
        with self.assertRaises(ValueError):
            engine.bundle_target(self.root, str(self.root.parent / "elsewhere.sas"))

    def test_egp_round_trip(self):
        with zipfile.ZipFile(self.root / "demo.egp", "w") as z:
            z.writestr("Program1/code.sas", "proc print; run;")
            z.writestr("project.xml", "<Project/>")
        for action in ("egp-inspect", "egp-extract"):
            item = self.wait_command(self.app.launch({"action": action, "project": "demo.egp"})["id"])
            self.assertEqual(item["status"], "SUCCESS")
        extracted = list(self.root.rglob(".pysas_egp_manifest.json"))[0].parent
        item = self.wait_command(self.app.launch({"action": "egp-pack", "source": str(extracted), "template": "demo.egp", "output": "updated.egp"})["id"])
        self.assertEqual(item["status"], "SUCCESS")
        with zipfile.ZipFile(self.root / "updated.egp") as z:
            self.assertEqual(z.read("project.xml"), b"<Project/>")

    def test_extracted_project_is_inspectable_and_exports_full_zip(self):
        with zipfile.ZipFile(self.root / "demo.egp", "w") as archive:
            archive.writestr("Program1/code.sas", "proc print;run;")
            archive.writestr("project.xml", "<Project/>")
        item=self.wait_command(self.app.launch({"action":"egp-extract","project":"demo.egp"})["id"])
        self.assertEqual(item["status"],"SUCCESS",item.get("message"))
        self.assertEqual(item["egp_result"]["programs"],1)
        detail=self.app.details(item["path"])
        self.assertEqual(detail["export_scope"],"project")
        self.assertTrue(any("01 SAS project files" in f["name"] for f in detail["files"]))
        job=self.app.exports.start("project",item["path"])
        deadline=time.monotonic()+5
        while self.app.exports.get(job["id"])["status"]=="WORKING" and time.monotonic()<deadline:time.sleep(.02)
        exported=self.app.exports.get(job["id"]);self.assertEqual(exported["status"],"READY",exported)
        with zipfile.ZipFile(self.app.resolve(exported["path"])) as archive:
            self.assertTrue(any("03. By process flow" in name for name in archive.namelist()))
            self.assertTrue(any(name.endswith("/.pysas_egp_manifest.json") for name in archive.namelist()))
        with self.assertRaises(ValueError):self.app.exports.start("project","runner/inbox")

    def test_path_escape_and_command_injection_rejected(self):
        for value in ("../outside.txt", str(self.root.parent / "outside.txt")):
            with self.assertRaises(ValueError):
                self.app.arguments({"action": "bundle-pack", "output": value})
            with self.assertRaises(ValueError):
                self.app.preview(value)
        with self.assertRaises(ValueError):
            self.app.arguments({"action": "shell", "command": "echo unsafe"})
        with self.assertRaises(ValueError):
            self.app.arguments({"action": "bundle-pack", "output": "pysas.py"})
        _, args = self.app.arguments({"action": "bundle-pack", "output": "name & literal.txt"})
        self.assertEqual(args[-1], str((self.root / "name & literal.txt").resolve()))

    def test_monitor_preserves_elapsed_and_status(self):
        item = {"id": "test", "tasks": {}}
        self.app.event(item, {"event": "plan", "tasks": [{"task_id": "A", "program": "prepare", "depends_on": [], "skip": False}]})
        self.app.event(item, {"event": "start", "key": "A", "name": "prepare", "kind": "task", "time": 100})
        self.app.event(item, {"event": "location", "key": "A", "path": self.root / "runs/test/tasks/A"})
        self.assertEqual(item["tasks"]["A"]["status"], "RUNNING")
        self.assertEqual(item["tasks"]["A"]["started"], 100)
        self.app.event(item, {"event": "finish", "key": "A", "status": "FAILED", "time": 107})
        self.assertEqual(item["tasks"]["A"]["elapsed"], 7)
        self.app.event(item, {"event": "summary", "path": self.root / "runs/test", "tasks": [{"task_id": "A", "program": "prepare", "status": "FAILED", "elapsed": 7}, {"task_id": "B", "program": "next", "status": "BLOCKED_DEPENDENCY", "elapsed": 0}]})
        self.assertEqual(item["tasks"]["B"]["status"], "BLOCKED_DEPENDENCY")

    def test_file_events_are_independent_of_partial_console_lines(self):
        from types import SimpleNamespace
        item = {"id": "mixed", "action": "run", "started": time.time(), "status": "RUNNING", "tasks": {}}
        self.app.commands["mixed"] = item
        event = {"event": "start", "key": "A", "name": "a.sas", "time": time.time()}
        finished = {"event": "finish", "key": "A", "name": "a.sas", "status": "SUCCESS", "elapsed": 2, "time": time.time()}
        events = self.app.storage / "mixed.events.jsonl"
        events.write_text(json.dumps(event) + "\n" + json.dumps(finished) + "\n", encoding="utf-8")
        console = self.app.storage / "mixed.txt"
        console.write_text("console text without newline", encoding="utf-8")
        process = SimpleNamespace(stdin=io.StringIO(), wait=lambda: 0, poll=lambda: 0)
        self.app.monitor_worker("mixed", process, events)
        self.assertEqual(item["tasks"]["A"]["status"], "SUCCESS")
        self.assertEqual(item["tasks"]["A"]["elapsed"], 2)
        self.assertEqual(console.read_text(), "console text without newline")

    def test_historical_status_and_duration(self):
        complete = self.root / "runner/runs/20260914__done"
        complete.mkdir(parents=True)
        (complete / "status.txt").write_text("status=SAS_ERROR\nsource=check.sas\nstarted=2026-09-14T12:00:00\nelapsed_seconds=65.4\n")
        unknown = self.root / "runner/runs/20260914__unfinished"
        unknown.mkdir()
        old_schedule = self.root / "runs/old__schedule"
        old_schedule.mkdir(parents=True)
        (old_schedule / "run_summary.csv").write_text("task_id,program,status,elapsed,depends_on,message\nA,one,SUCCESS,10,,\nB,two,SUCCESS,10,,\n")
        rows = {r["name"]: r for r in self.app.history()}
        self.assertEqual(rows["check.sas"]["elapsed"], 65.4)
        self.assertEqual(rows["check.sas"]["status"], "SAS_ERROR")
        self.assertEqual(rows[unknown.name]["status"], "UNKNOWN")
        self.assertIsNone(rows[old_schedule.name]["elapsed"])
        self.assertEqual(rows[old_schedule.name]["status"], "SUCCESS")

    def test_interrupted_commands_are_unknown_on_restart(self):
        item = {"id": "stale", "action": "watch", "status": "RUNNING", "tasks": {"file": {"status": "RUNNING"}}}
        self.app.save(item)
        restored = ui.Workbench(self.root)
        self.assertEqual(restored.commands["stale"]["status"], "UNKNOWN")
        self.assertEqual(restored.commands["stale"]["tasks"]["file"]["status"], "UNKNOWN")

    def test_configured_inputs_are_listed_and_passed_to_engine(self):
        with tempfile.TemporaryDirectory() as folder:
            inputs = Path(folder).resolve()
            (inputs / 'job.sas').write_text('run;')
            (inputs / 'project.egp').write_text('fake')
            (inputs / '_init.sas').write_text('init;')
            self.app.update_folders({'inputs': str(inputs), 'init': str(inputs)})
            self.assertIn(str(inputs / 'job.sas'), self.app.inventory())
            from types import SimpleNamespace
            with patch('pysas_ui.os', SimpleNamespace(name='nt')):
                _, args = self.app.arguments({'action': 'run', 'program': str(inputs / 'job.sas')})
            self.assertEqual(args[args.index('--init-dir') + 1], str(inputs))
            self.assertEqual(args[args.index('--template') + 1], str(inputs / 'project.egp'))
            self.assertEqual(ui.Workbench(self.root).folders()['inputs'], str(inputs))
            self.app.commands['active'] = {'status': 'RUNNING'}
            with self.assertRaisesRegex(ValueError, 'active commands'):
                self.app.update_folders({'inputs': str(self.root)})

    def test_native_execution_gate(self):
        if os.name != "nt":
            with self.assertRaisesRegex(ValueError, "Windows"):
                self.app.arguments({"action": "watch"})
        from types import SimpleNamespace
        with patch("pysas_ui.os", SimpleNamespace(name="nt")):
            with self.assertRaisesRegex(ValueError, "Workers"):
                self.app.arguments({"action": "watch", "workers": 0.2})

    def test_excel_preview_is_bounded(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl is optional locally")
        book = openpyxl.Workbook()
        for n in range(150):
            book.active.append([n, "value"])
        book.save(self.root / "tables.xlsx")
        result = self.app.preview("tables.xlsx")
        self.assertEqual(len(result["sheets"][0]["rows"]), 101)


class ObservationTests(unittest.TestCase):
    def test_single_file_stop_requested_before_eg_submission_is_forwarded_to_engine(self):
        engine = worker.load_engine(ROOT / 'pysas.py')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); control = root / 'run.stop'; control.touch()
            with contextlib.redirect_stdout(io.StringIO()):
                worker.observe(engine, cancel_file=str(control))
                with patch.object(engine.subprocess, 'Popen', side_effect=AssertionError('Stopped run must not start EG')):
                    rc, text = engine.execute_eg('RUNFILE', root/'p.egp', root/'source.sas', 'test.sas', 0, 0, root/'result', False)
            self.assertEqual(rc, 130); self.assertIn('Stopped by user before', text)

    def test_adapter_calls_original_functions_and_reports_events(self):
        engine = worker.load_engine(ROOT / "pysas.py")
        calls = []
        def fake_job(source, *args, **kwargs):
            calls.append((source, args, kwargs))
            engine.execute_eg("RUNFILE", Path("p.egp"), source, "test", 0, 0, Path("run"), False)
            return {"name": source.name, "status": "SUCCESS", "elapsed": 2.5, "run_dir": Path("run")}
        engine.run_job = fake_job
        engine.execute_eg = lambda *a: (0, "done")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            worker.observe(engine)
            result = engine.run_job(Path("hello.sas"), "sentinel", tables=True)
        self.assertEqual(calls, [(Path("hello.sas"), ("sentinel",), {"tables": True})])
        self.assertEqual(result["elapsed"], 2.5)
        events = [json.loads(line[len(worker.PREFIX):]) for line in buffer.getvalue().splitlines()]
        self.assertEqual([e["event"] for e in events], ["start", "location", "finish"])
        self.assertEqual(events[-1]["elapsed"], 2.5)

    def test_exceptions_are_observed_then_reraised(self):
        engine = worker.load_engine(ROOT / "pysas.py")
        def fail(*args, **kwargs):
            raise RuntimeError("automation failed")
        engine.run_job = fail
        with contextlib.redirect_stdout(io.StringIO()) as output:
            worker.observe(engine)
            with self.assertRaisesRegex(RuntimeError, "automation failed"):
                engine.run_job(Path("bad.sas"))
        self.assertIn('"status": "FAILED"', output.getvalue())

    def test_watcher_stop_allows_running_job_to_finish(self):
        # Exercise the real adapter control pipe on Windows and POSIX without SAS.
        with tempfile.TemporaryDirectory() as folder:
            engine = Path(folder) / "fake_engine.py"
            engine.write_text("""import concurrent.futures, time
from pathlib import Path
def execute_eg(*a): return (0, '')
def run_job(source):
    time.sleep(0.6)
    return dict(name=source.name, status='SUCCESS', elapsed=0.6, run_dir=Path('run'))
def scheduler_task(*a): pass
def load_schedule(*a): return []
def write_summary(*a): pass
def main(args):
    executor = concurrent.futures.ThreadPoolExecutor(1)
    executor.submit(run_job, Path('test.sas'))
    try:
        while True: time.sleep(0.05)
    except KeyboardInterrupt:
        print('Watcher stopped; waiting for jobs.', flush=True)
        return 130
    finally: executor.shutdown(wait=True)
""")
            process = subprocess.Popen([sys.executable, "-u", str(ROOT / "ui_worker.py"), str(engine), "runner", "watch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
            try:
                while True:
                    first = process.stdout.readline()
                    if not first or '"event": "start"' in first:
                        break
                self.assertIn('"event": "start"', first)
                output, errors = process.communicate("stop\n", timeout=10)
                self.assertEqual(process.returncode, 130, errors)
                self.assertIn('"status": "SUCCESS"', output)
                self.assertIn("waiting for jobs", output)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        shutil.copy2(ROOT / "pysas.py", self.root / "pysas.py")
        self.server = ui.make_server(self.root)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        result = response.status, response.read(), dict(response.getheaders())
        connection.close()
        return result

    def test_graph_auto_click_requires_an_app_window_and_rechecks_before_keeping_awake(self):
        path = '/api/graph-auto-click'
        headers = {'X-PySAS-Token': self.server.token}
        self.assertEqual(self.request('POST', path, '{}')[0], 403)
        self.assertEqual(self.request('POST', path, '{}', headers)[0], 400)
        calls = []
        awake = ui.KeepAwake(lambda flags: calls.append(flags) or 1)
        auto_click = Mock()
        auto_click.prepare.return_value = 'hover'
        auto_click.click.side_effect = [False, True]
        with patch.object(self.server.app, 'awake', awake), patch.object(self.server.app, 'auto_click', auto_click):
            status, raw, _ = self.request('POST', path, '{}', headers)
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw), {'ticket': 'hover'})
            self.assertEqual(calls, [])
            status, raw, _ = self.request('POST', path, '{"ticket":"hover"}', headers)
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw), {'clicked': False})
            self.assertEqual(calls, [])
            status, raw, _ = self.request('POST', path, '{"ticket":"hover"}', headers)
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw), {'clicked': True})
            self.assertEqual(calls, [3])
            self.assertFalse(awake.status()['enabled'])

    def test_submit_ack_precedes_preparation_and_state_stop_remain_available(self):
        headers = {'X-PySAS-Token': self.server.token}
        self.assertEqual(self.request('POST', '/api/submit', '{"action":"bundle-pack"}')[0], 403)
        entered, release = threading.Event(), threading.Event(); original = self.server.app.arguments
        def delayed(data):
            entered.set(); release.wait(5); return original(data)
        with patch.object(self.server.app, 'arguments', side_effect=delayed), patch('pysas_ui.subprocess.Popen', side_effect=AssertionError('Cancelled preparation cannot launch')):
            try:
                started = time.monotonic()
                status, raw, _ = self.request('POST', '/api/submit', '{"action":"bundle-pack"}', headers)
                self.assertEqual(status, 200, raw); self.assertLess(time.monotonic()-started, 1)
                result = json.loads(raw); self.assertTrue(result['command']['preparing']); self.assertTrue(entered.wait(1))
                status, raw, _ = self.request('GET', '/api/state')
                self.assertEqual(status, 200, raw); self.assertEqual(json.loads(raw)['commands'][0]['id'], result['id'])
                status, raw, _ = self.request('POST', '/api/stop', json.dumps({'id': result['id']}), headers)
                self.assertEqual(status, 200, raw)
            finally: release.set()
            deadline = time.monotonic()+5
            while self.server.app.launches.working() and time.monotonic()<deadline: time.sleep(.01)
        self.assertEqual(self.server.app.commands[result['id']]['status'], 'CANCELLED')

    def test_graph_manual_authoring_import_and_refresh_sections_do_not_execute(self):
        import ui_task_graph
        headers={'X-PySAS-Token':self.server.token}
        status,raw,response_headers=self.request('GET','/api/task-graph-manual')
        self.assertEqual(status,200,raw);self.assertIn('attachment',response_headers['Content-Disposition']);self.assertIn(b'pysas-task-graph-authoring-1',raw)
        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        source = Path(external.name).resolve() / 'Project code.sas'
        source.write_text('* (please do not delete) section_start: First;\n%put first;\n* (please do not delete) section_end: First;')
        value=dict(format=ui_task_graph.AUTHORING_FORMAT,name='AI',setup=[],nodes=[dict(id='A',name='A',rows=[dict(file=str(source),mode='section',sections=['First'])])],edges=[])
        with patch.object(self.server.app,'launch',side_effect=AssertionError('Import/refresh cannot execute')):
            status,raw,_=self.request('POST','/api/task-graph-import',json.dumps(value),headers);self.assertEqual(status,200,raw);document=json.loads(raw)['graph']
            self.assertEqual(document['nodes'][0]['rows'][0]['file']['sections'],['First'])
            source.write_text('* (please do not delete) section_start: Second;\n%put second;\n* (please do not delete) section_end: Second;')
            path_payload = json.dumps({'path': str(source), 'link': True})
            status, raw, _ = self.request('POST', '/api/task-graph-source', path_payload, headers)
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw)['origin_path'], str(source))
            self.assertEqual(json.loads(raw)['sections'], ['Second'])
            self.assertEqual(self.request('POST', '/api/stream-file', path_payload, headers)[0], 400)
            self.assertEqual(self.request('POST', '/api/task-graph-source', path_payload)[0], 403)
            status,raw,_=self.request('POST','/api/task-graph-refresh',json.dumps({'graph':document}),headers);self.assertEqual(status,200,raw)
            updated=json.loads(raw)['graph'];self.assertEqual(updated['nodes'][0]['rows'][0]['file']['sections'],['Second']);self.assertEqual(updated['nodes'][0]['rows'][0]['sections'],['First'])
        self.assertEqual(self.request('GET','/graph-layout.js')[0],200)
        self.assertEqual(self.request('POST','/api/task-graph-refresh','{}')[0],403)

    def test_project_and_refresh_http_routes_keep_folder_versions_and_refresh_known_sources(self):
        import ui_stream
        headers = {'X-PySAS-Token': self.server.token}
        source = self.root/'extract.sas'; source.write_text('%let ids=1;')
        connection = self.root/'connection.egp'; connection.write_bytes(b'egp')
        document = dict(format=ui_stream.FORMAT, name='Fresh stream', egp=ui_stream.describe(self.server.app, connection), rows=[dict(id='one',file=ui_stream.describe(self.server.app, source))])
        source.write_text('%let ids=2;\n%put &ids.;')
        status, raw, _ = self.request('POST', '/api/stream-refresh', json.dumps({'stream':document}), headers)
        self.assertEqual(status, 200, raw); fresh = json.loads(raw)
        self.assertEqual(fresh['stream']['rows'][0]['file']['lines'], 2); self.assertGreater(fresh['checked_at'], 0)
        self.assertNotEqual(fresh['stream']['rows'][0]['file']['sha256'], document['rows'][0]['file']['sha256'])
        result = self.server.app.launches.start({'action':'bundle-pack'})
        deadline=time.monotonic()+8
        while (self.server.app.launches.working() or self.server.app.processes) and time.monotonic()<deadline: time.sleep(.01)
        self.assertEqual(self.server.app.commands[result['id']]['status'], 'SUCCESS')
        import ui_projects
        project = ui_projects.listing(self.server.app)[0]
        status, raw, _ = self.request('POST', '/api/project-name', json.dumps({'id':project['id'],'name':'Daily extracts'}), headers)
        self.assertEqual(status, 200, raw)
        status, raw, _ = self.request('GET', '/api/project-details?id='+project['id'])
        self.assertEqual(status, 200, raw); detail=json.loads(raw)
        self.assertEqual(detail['name'], 'Daily extracts'); self.assertEqual(detail['project_versions'][0]['id'], result['id'])
        with patch('windows_clipboard.copy_file') as clipboard:
            status, raw, _ = self.request('POST', '/api/project-copy', json.dumps({'id':project['id']}), headers)
            self.assertEqual(status, 200, raw); self.assertTrue(clipboard.call_args.args[0].is_file())
        with patch.object(self.server.app.launches, 'start', return_value={'id':'next','command':{}}) as start:
            status, raw, _ = self.request('POST', '/api/project-update', json.dumps({'id':project['id']}), headers)
            self.assertEqual(status, 200, raw); self.assertEqual(start.call_args.args[0]['action'], 'bundle-pack')
            status, raw, _ = self.request('POST', '/api/rerun', json.dumps({'command':result['id']}), headers)
            self.assertEqual(status, 200, raw); self.assertEqual(start.call_args.args[0].get('code_root') or str(self.server.app.root), str(self.server.app.root))

    def test_graph_http_upload_save_validate_and_launch_use_existing_worker(self):
        headers={'X-PySAS-Token':self.server.token}
        self.assertEqual(self.request('POST','/api/graphs','{}')[0],403)
        status,body,_=self.request('POST','/api/upload?target=graph&name=extract.sas',b'%put example;',headers)
        self.assertEqual(status,200,body);source=json.loads(body)['path']
        self.assertTrue(source.startswith('tasks/graph-sources/'))
        self.assertEqual(self.request('POST','/api/upload?target=graph&name=bad.py',b'code',headers)[0],400)
        project=self.root/'connection.egp';project.write_bytes(b'template')
        graph=dict(format='pysas-graph-1',id='http_graph',name='HTTP graph',workers=10,connection=str(project),setup=[],
                   nodes=[dict(id='A',name='Extract',source=dict(type='file',path=source),x=60,y=60)],edges=[])
        payload=json.dumps({'graph':graph})
        status,body,_=self.request('POST','/api/graphs',payload,headers)
        self.assertEqual(status,200,body);saved=json.loads(body)
        status,body,_=self.request('GET','/api/graphs?id=http_graph')
        self.assertEqual(status,200);self.assertEqual(json.loads(body)['revision'],saved['revision'])
        status,body,_=self.request('GET','/api/graphs')
        self.assertEqual(json.loads(body)['sources'],[source]);self.assertEqual(status,200)
        self.assertEqual(self.request('POST','/api/graphs',payload,headers)[0],400)
        status,body,_=self.request('POST','/api/graph-validate',payload,headers)
        self.assertEqual(status,200,body);self.assertEqual(json.loads(body)['nodes'],1)
        with patch.object(self.server.app,'launch',return_value={'id':'graph_worker'}) as launch:
            status,body,_=self.request('POST','/api/graph-run',payload,headers)
            self.assertEqual(status,200,body);self.assertEqual(json.loads(body)['id'],'graph_worker')
            self.assertEqual(launch.call_args.args[0]['action'],'schedule')
        self.assertEqual(self.request('GET','/graph.js')[0],200)

    def test_stream_http_upload_compose_download_portable_restore_and_worker_routing(self):
        import ui_stream
        from urllib.parse import quote
        headers={'X-PySAS-Token':self.server.token}
        self.assertEqual(self.request('POST','/api/stream-source','{}')[0],403)
        status,body,_=self.request('POST','/api/upload?target=stream&name=sample.sas',b'%let ids=12;\n%put &ids.;',headers)
        self.assertEqual(status,200,body);source=json.loads(body)
        status,body,_=self.request('POST','/api/upload?target=stream&name=connection.egp',b'project',headers)
        self.assertEqual(status,200,body);project=json.loads(body)
        document=dict(format=ui_stream.FORMAT,name='HTTP stream',egp=project,server_program='',
                      rows=[dict(id='one',file=source,mode='lines',row_start=None,row_end=1,section='')],
                      export_html=True,export_tables=False,consolidate_tables=False)
        payload=json.dumps({'stream':document})
        status,body,_=self.request('POST','/api/stream-source',payload,headers)
        self.assertEqual(status,200,body);path=json.loads(body)['path']
        status,body,_=self.request('GET','/api/download?path='+quote(path))
        self.assertEqual(status,200);self.assertIn(b'%let ids=12;',body);self.assertNotIn(b'%put &ids.;',body)
        status,body,_=self.request('POST','/api/stream-export',payload,headers)
        self.assertEqual(status,200,body);saved=self.server.app.resolve(json.loads(body)['path']).read_bytes()
        status,body,_=self.request('POST','/api/stream-import',saved,headers)
        self.assertEqual(status,200,body);restored=json.loads(body)['stream']
        self.assertEqual(restored['rows'][0]['row_end'],1);self.assertNotEqual(restored['egp']['path'],project['path'])
        status,body,_=self.request('POST','/api/stream-estimate',payload,headers)
        self.assertEqual(status,200,body);self.assertIsNone(json.loads(body)['seconds'])
        with patch.object(self.server.app,'launch',return_value={'id':'stream-worker'}) as launch:
            status,body,_=self.request('POST','/api/stream-run',payload,headers)
            self.assertEqual(status,200,body);self.assertEqual(launch.call_args.args[0]['action'],'stream')
        self.assertEqual(self.request('GET','/stream.js')[0],200)
        self.assertEqual(self.request('POST','/api/stream-import',b'{invalid',headers)[0],400)

    def test_task_graph_editor_routes_round_trip_json_without_a_library_or_execution(self):
        import ui_task_graph
        headers={'X-PySAS-Token':self.server.token}
        self.assertEqual(self.request('POST','/api/task-graph-import','{}')[0],403)
        value=dict(format=ui_task_graph.FORMAT,id='task_plan',name='HTTP task plan',nodes=[dict(id='A',name='Extract',x=-30,y=70,rows=[dict(id='sourceA',source_kind='inline',code='%let ids=12;')]),dict(id='B',name='Report',x=400,y=100,rows=[dict(id='sourceB',source_kind='inline',code='%put &ids.;')])],setup=[],edges=[{'from':'A','to':'B'}],viewport=dict(x=-130,y=200,zoom=.75))
        payload=json.dumps({'graph':value})
        with patch.object(self.server.app,'launch',side_effect=AssertionError('Editor cannot execute SAS')):
            self.assertEqual(self.request('POST','/api/task-graphs',payload,headers)[0],404)
            self.assertEqual(self.request('GET','/api/task-graphs?id=task_plan')[0],404)
            status,body,_=self.request('POST','/api/task-graph-import',json.dumps(value),headers)
            self.assertEqual(status,200,body);self.assertEqual(json.loads(body)['graph']['viewport'],value['viewport'])
            status,body,_=self.request('POST','/api/task-graph-check',payload,headers);self.assertEqual(status,200,body);self.assertEqual(json.loads(body)['edges'],1)
            nested=dict(value,id='nested_check',nodes=[dict(id='Group',name='Inner graph',kind='graph',graph=value)],edges=[])
            status,body,_=self.request('POST','/api/task-graph-check',json.dumps({'graph':nested}),headers);self.assertEqual(status,200,body)
            self.assertEqual(json.loads(body),dict(nodes=3,setup=0,edges=1,graphs=2))
            status,raw,_=self.request('POST','/api/task-graph-file',payload,headers);self.assertEqual(status,200,raw)
            self.assertNotIn('assets',json.loads(raw));self.assertEqual(json.loads(raw)['format'],ui_task_graph.FILE_FORMAT)
            status,body,_=self.request('POST','/api/task-graph-import',raw,headers);self.assertEqual(status,200,body);restored=json.loads(body)['graph']
            self.assertEqual(restored['edges'],value['edges']);self.assertEqual(restored['id'],value['id'])
            self.assertFalse((self.server.app.settings/'graphs').is_dir())
        for path in ('/source-cards.js','/graph.css'):
            status,body,_=self.request('GET',path);self.assertEqual(status,200,body)
        value['edges'].append({'from':'B','to':'A'})
        self.assertEqual(self.request('POST','/api/task-graph-check',json.dumps({'graph':value}),headers)[0],400)

    def test_graph_browse_links_an_external_original_path_and_handles_cancel(self):
        from types import SimpleNamespace

        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        source = Path(external.name).resolve() / 'Linked project.SAS'
        source.write_text('%put linked;', encoding='utf-8')
        headers={'X-PySAS-Token':self.server.token};payload=json.dumps({'suffix':'.sas'})
        self.assertEqual(self.request('POST','/api/task-graph-browse',payload)[0],403)
        with patch('pysas_ui.os',SimpleNamespace(name='nt',path=os.path)),patch('windows_app.browse_source',side_effect=[str(source),None]):
            status,raw,_=self.request('POST','/api/task-graph-browse',payload,headers)
            self.assertEqual(status,200,raw);self.assertEqual(json.loads(raw)['file']['origin_path'],str(source))
            status,raw,_=self.request('POST','/api/task-graph-browse',payload,headers)
            self.assertEqual(status,200,raw);self.assertIsNone(json.loads(raw)['file'])
        self.assertFalse((self.server.app.tasks/'stream-sources').exists())

    def test_stream_preparation_returns_a_job_while_source_analysis_remains_available(self):
        import egp_extract
        headers={'X-PySAS-Token':self.server.token}
        self.assertEqual(self.request('POST','/api/stream-job','{}')[0],403)
        project=self.root/'connection.egp'
        with zipfile.ZipFile(project,'w') as archive:
            archive.writestr('project.xml','<ProjectCollection><Elements><Element Type="SAS.EG.ProjectElements.CodeTask"><Element><ID>A</ID><Label>Setup</Label></Element></Element></Elements></ProjectCollection>')
            archive.writestr('A/code.sas',b'%let ids=12;')
        entered,release=threading.Event(),threading.Event();original=egp_extract.inspect_project
        def delayed(value):entered.set();release.wait(5);return original(value)
        with patch.object(egp_extract,'inspect_project',side_effect=delayed):
            try:
                status,body,_=self.request('POST','/api/stream-job',json.dumps({'kind':'connection'}),headers)
                self.assertEqual(status,200,body);job=json.loads(body);self.assertEqual(job['status'],'WORKING');self.assertTrue(entered.wait(1))
                status,body,_=self.request('GET','/api/stream-job?id='+job['id'])
                self.assertEqual(status,200,body);self.assertEqual(json.loads(body)['status'],'WORKING')
                code='* (please do not delete) section_start: Macro;\n%let ids=12;\n* (please do not delete) section_end: Macro;'
                status,body,_=self.request('POST','/api/stream-analyze',json.dumps({'code':code}),headers)
                self.assertEqual(status,200,body);self.assertEqual(json.loads(body)['sections'],['Macro'])
                status,body,_=self.request('GET','/api/state');self.assertEqual(status,200,body)
            finally:release.set()
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            _,body,_=self.request('GET','/api/stream-job?id='+job['id']);result=json.loads(body)
            if result['status']!='WORKING':break
            time.sleep(.01)
        self.assertEqual(result['status'],'READY',result);project=result['result']['egp']
        status,body,_=self.request('POST','/api/stream-job',json.dumps({'kind':'program','project':project,'program_id':'A'}),headers)
        self.assertEqual(status,200,body);identifier=json.loads(body)['id']
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            _,body,_=self.request('GET','/api/stream-job?id='+identifier);result=json.loads(body)
            if result['status']!='WORKING':break
            time.sleep(.01)
        self.assertEqual(result['status'],'READY',result);self.assertEqual(result['result']['file']['lines'],1)
        self.assertEqual(self.server.app.resolve(result['result']['file']['path']).read_bytes(),b'%let ids=12;')
        self.assertEqual(self.request('GET','/api/stream-job?id=not-a-job')[0],400)
        self.assertEqual(self.request('POST','/api/stream-job',json.dumps({'kind':'unknown'}),headers)[0],400)
        self.assertEqual(self.request('POST','/api/stream-analyze',json.dumps({'code':12}),headers)[0],400)

    def test_log_summary_and_context_http(self):
        log=self.root/'sample.log';log.write_text('ERROR: first\nNOTE: done\nWARNING: last\n')
        status,body,_=self.request('GET','/api/log-summary?path=sample.log')
        self.assertEqual(status,200,body)
        result=json.loads(body)
        self.assertEqual(result['counts'],dict(error=1,warning=1))
        from urllib.parse import urlencode
        status,body,_=self.request('GET','/api/log-summary?'+urlencode(dict(path='sample.log',issue=0,revision=result['revision'])))
        self.assertEqual(status,200,body)
        self.assertEqual(json.loads(body)['context']['selected_line'],1)
        for query in ['path=../outside.log','path=pysas.py','path=sample.log&kind=invalid']:
            self.assertEqual(self.request('GET','/api/log-summary?'+query)[0],400)

    def test_shared_work_settings_http_and_state(self):
        body = json.dumps(dict(enabled=True, path='/server/work', libref='vdi'))
        headers = {'X-PySAS-Token': self.server.token}
        self.assertEqual(self.request('POST', '/api/shared-work', body)[0], 403)
        status, payload, _ = self.request('POST', '/api/shared-work', body, headers)
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)['libref'], 'VDI')
        status, payload, _ = self.request('GET', '/api/state')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)['shared_work']['path'], '/server/work')
        self.assertIn('remaining', json.loads(payload))
        self.assertEqual(self.request('POST', '/api/shared-work', json.dumps(dict(enabled=True, path='')), headers)[0], 400)

    def test_parameter_editor_http_save_load_and_legacy_import(self):
        headers = {'X-PySAS-Token': self.server.token}
        status, body, _ = self.request('POST', '/api/parameters/save', json.dumps({'name':'_cases.sas','text':'%let ids=1;'}), headers)
        self.assertEqual(status, 200, body)
        status, body, _ = self.request('GET', '/api/parameters?name=_cases.sas')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['text'], '%let ids=1;')
        status, body, _ = self.request('POST', '/api/parameters/import?name=cases.sas', '%let city=café;'.encode('cp1252'), headers)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['text'], '%let city=café;')
        self.assertFalse((self.server.app.storage/'parameters/cases.sas').exists())
        status, _, _ = self.request('POST', '/api/parameters/save', '{}')
        self.assertEqual(status, 403)
        status, _, _ = self.request('POST', '/api/parameters/import?name=bad.py', b'code', headers)
        self.assertEqual(status, 400)

    def test_single_run_plan_http_uses_exact_form_override_and_downloads_full_log(self):
        headers={'X-PySAS-Token':self.server.token}
        (self.root/'job.sas').write_text('target;')
        (self.root/'_auto.sas').write_text('auto;')
        (self.root/'override.SAS').write_text('override;')
        data=dict(program='job.sas',initialization_mode='override',lib='override.SAS',use_parameters=True,parameters_name='_cases.sas',parameters_text='%let ids=1;')
        payload=json.dumps(data)
        self.assertEqual(self.request('POST','/api/run-plan',payload)[0],403)
        status,body,_=self.request('POST','/api/run-plan',payload,headers)
        self.assertEqual(status,200,body);plan=json.loads(body)
        self.assertEqual([f['name'] for f in plan['files']],['override.SAS','_cases.sas','job.sas'])
        self.assertEqual(plan['files'][0]['path'],str((self.root/'override.SAS').resolve()))
        self.assertIsNone(plan['files'][1]['path'])
        for extra in ({'lib':''},{'lib':'../outside.sas'},{'initialization_mode':'bad'}):
            self.assertEqual(self.request('POST','/api/run-plan',json.dumps({**data,**extra}),headers)[0],400)
        prepared=pysas.single_file_inputs(self.root/'job.sas',self.root/'override.SAS',self.root,self.root/'runner/inbox',parameter_text='%let ids=1;',parameter_name='_cases.sas')
        folder=self.server.app.tasks/'files/test';folder.mkdir(parents=True)
        (folder/'logs').mkdir();(folder/'logs/sas.log').write_text('NOTE: sample output')
        log=pysas.write_run_log(folder,prepared['plan'],'SUCCESS',1)
        from urllib.parse import urlencode
        status,body,_=self.request('GET','/api/download?'+urlencode({'path':self.server.app.relative(log)}))
        self.assertEqual(status,200,body);self.assertIn(b'FILES IN SUBMISSION ORDER',body);self.assertIn(b'NOTE: sample output',body)

    def test_copy_file_post_requires_token_and_passes_real_file_not_its_text(self):
        folder = self.root/'runs/copy'; folder.mkdir(parents=True)
        headers = {'X-PySAS-Token': self.server.token}
        with patch.object(ui.windows_clipboard, 'copy_file') as clipboard:
            for name in ('full.log', 'results.xlsx'):
                path = folder/name
                contents = bytes(range(256)); path.write_bytes(contents)
                body = json.dumps({'path': 'runs/copy/'+name})
                self.assertEqual(self.request('POST', '/api/copy-file', body)[0], 403)
                clipboard.assert_not_called()
                status, response, _ = self.request('POST', '/api/copy-file', body, headers)
                self.assertEqual(status, 200, response)
                self.assertEqual(json.loads(response), {'name': name})
                clipboard.assert_called_once_with(path.resolve())
                self.assertEqual(path.read_bytes(), contents)
                clipboard.reset_mock()
            for path in ('../outside.log', 'runs/copy', 'runs/copy/missing.log'):
                self.assertEqual(self.request('POST', '/api/copy-file', json.dumps({'path':path}), headers)[0], 400)
            clipboard.assert_not_called()
            self.assertEqual(self.request('POST', '/api/copy-file', body, {**headers, 'Origin':'https://evil.example'})[0], 403)
            clipboard.side_effect = OSError('Clipboard busy')
            status, response, _ = self.request('POST', '/api/copy-file', body, headers)
            self.assertEqual(status, 400)
            self.assertIn('Clipboard busy', json.loads(response)['error'])
        self.assertEqual(self.request('GET', '/api/copy-file')[0], 404)

    def test_server_catalog_http_and_snapshot_download(self):
        path = self.server.app.storage/'artifacts/catalog/server-catalog.json'
        path.parent.mkdir(parents=True)
        payload = dict(libraries=[], tables=[], label='Test connection', captured=1)
        ui.atomic_json(path, payload)
        self.server.app.commands['catalog'] = dict(id='catalog', action='server-refresh', status='SUCCESS', started=1, tasks={}, server=dict(label='Test connection', snapshot=self.server.app.relative(path)))
        status, body, _ = self.request('GET', '/api/server-catalog?id=catalog')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), payload)
        status, body, _ = self.request('GET', '/api/download?path=.pysas-ui/artifacts/catalog/server-catalog.json')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), payload)
        self.assertEqual(self.request('GET', '/api/server-catalog?id=unknown')[0], 400)

    def test_saved_data_http_roundtrip_and_folder_zip(self):
        folder = self.root / 'runs' / 'old'
        folder.mkdir(parents=True)
        (folder / 'schedule.log').write_text('full log')
        status, archive, headers = self.request('GET', '/api/backup')
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'application/zip')
        status, body, _ = self.request('POST', '/api/restore', archive)
        self.assertEqual(status, 403)
        status, body, _ = self.request('POST', '/api/restore', archive, {'X-PySAS-Token': self.server.token})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['runs'], 1)
        status, body, _ = self.request('GET', '/api/run-zip?path=runs/old')
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            self.assertEqual(z.read('old/schedule.log'), b'full log')
        status, body, _ = self.request('GET', '/api/run-zip?path=.pysas-ui')
        self.assertEqual(status, 400)
        status, body, _ = self.request('POST', '/api/estimate', json.dumps({'program': 'new.sas'}), {'X-PySAS-Token': self.server.token})
        self.assertEqual(status, 200, body)
        self.assertIsNone(json.loads(body)['seconds'])

    def test_background_export_download_copy_and_cleanup_http(self):
        headers={'X-PySAS-Token':self.server.token}
        body=json.dumps({'scope':'configs'})
        self.assertEqual(self.request('POST','/api/export',body)[0],403)
        status,body,_=self.request('POST','/api/export',body,headers)
        self.assertEqual(status,200,body);identifier=json.loads(body)['id']
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            status,body,_=self.request('GET','/api/export-status?id='+identifier)
            job=json.loads(body)
            if job['status']!='WORKING':break
            time.sleep(.02)
        self.assertEqual(job['status'],'READY',job)
        status,body,_=self.request('GET','/api/download?export='+identifier)
        self.assertEqual(status,200)
        with zipfile.ZipFile(io.BytesIO(body)) as z:self.assertEqual(json.loads(z.read('manifest.json'))['scope'],'configs')
        with patch.object(ui.windows_clipboard,'copy_file') as copy:
            status,body,_=self.request('POST','/api/copy-file',json.dumps({'export':identifier}),headers)
            self.assertEqual(status,200,body);copy.assert_called_once()
        folder=self.root/'runner/runs/failed';folder.mkdir(parents=True);(folder/'status.txt').write_text('status=FAILED\n')
        self.assertEqual(self.request('POST','/api/cleanup',json.dumps({'mode':'failed'}))[0],403)
        status,body,_=self.request('POST','/api/cleanup',json.dumps({'mode':'failed'}),headers)
        self.assertEqual(status,200,body);plan=json.loads(body);self.assertEqual(plan['runs'],1)
        self.assertTrue(folder.exists())
        status,body,_=self.request('POST','/api/cleanup',json.dumps({'token':plan['token']}),headers)
        self.assertEqual(status,200,body);self.assertFalse(folder.exists())
        self.assertEqual(self.request('GET','/keyboard.js')[0],200)

    def test_combined_schedule_log_download_is_complete(self):
        folder = self.root/'runs'/'combined'; folder.mkdir(parents=True)
        body = ('NOTE: schedule log\n'*30000 + 'LAST LINE café\n').encode('utf-8')
        (folder/'schedule.log').write_bytes(body)
        status, downloaded, headers = self.request('GET', '/api/download?path=runs/combined/schedule.log')
        self.assertEqual(status, 200)
        self.assertEqual(downloaded, body)
        self.assertIn('schedule.log', headers['Content-Disposition'])

    def test_bundle_download_retains_each_completed_output(self):
        with tempfile.TemporaryDirectory() as directory:
            code_root = Path(directory)
            (code_root / 'job.sas').write_text('data first; run;')
            headers = {'X-PySAS-Token': self.server.token, 'Content-Type': 'application/json'}
            status, body, _ = self.request('POST', '/api/launch', json.dumps({'action':'bundle-pack','code_root':str(code_root)}), headers)
            self.assertEqual(status, 200, body)
            identifier = json.loads(body)['id']
            deadline = time.monotonic() + 10
            while identifier in self.server.app.processes and time.monotonic() < deadline:
                time.sleep(.05)
            item = self.server.app.commands[identifier]
            self.assertEqual(item['status'], 'SUCCESS', item)
            self.assertIn('download', item)
            original = (code_root / 'codebase.sasbundle.txt').read_bytes()
            (code_root / 'codebase.sasbundle.txt').write_text('later bundle')
            status, body, headers = self.request('GET', '/api/download?command=' + identifier)
            self.assertEqual(status, 200)
            self.assertEqual(body, original)
            self.assertIn('attachment', headers['Content-Disposition'])
            self.assertEqual(self.request('GET','/api/download?command=missing')[0],400)

    def test_second_launcher_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "already running"):
            ui.make_server(self.root)

    def test_serves_ui_assets_and_state(self):
        for path in ("/", "/app.js", "/style.css", "/icon.svg", "/api/state"):
            status, body, headers = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn("Content-Security-Policy", headers)
        _, body, _ = self.request("GET", "/api/state")
        self.assertIn("token", json.loads(body))

    def test_http_upload_and_folder_settings(self):
        headers = {'X-PySAS-Token': self.server.token, 'Content-Type': 'application/json'}
        status, body, _ = self.request('POST', '/api/folders', json.dumps({'inputs': str(self.root), 'init': str(self.root), 'inbox': str(self.root / 'runner/inbox')}), headers)
        self.assertEqual(status, 200, body)
        status, body, _ = self.request('POST', '/api/upload?target=init&name=_setup.sas', b'init;', headers)
        self.assertEqual(status, 200, body)
        self.assertEqual((self.root / '_setup.sas').read_bytes(), b'init;')
        self.assertEqual(self.request('POST', '/api/upload?target=init&name=job.sas', b'run;', headers)[0], 400)
        self.assertEqual(self.request('POST', '/api/upload?target=inputs&name=secret.sas', b'run;')[0], 403)
        self.assertEqual(self.request('POST', '/api/upload?target=inbox&name=job.sas', b'run;', headers)[0], 200)
        deadline = time.monotonic() + 3
        while not self.server.app.state()['queued'] and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(self.server.app.state()['queued'], ['job.sas'])
        self.assertEqual(self.request('POST', '/api/upload?target=inbox&name=job.sas', b'edit;', headers)[0], 400)
        self.assertEqual((self.root / 'runner/inbox/job.sas').read_bytes(), b'run;')

    def test_cross_origin_host_and_missing_token_rejected(self):
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("GET", "/api/state", headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.request("POST", "/api/launch", body='{"action":"bundle-pack"}')[0], 403)
        self.assertEqual(self.request("GET", "/api/preview?path=../outside.txt")[0], 400)


class PackagingTests(unittest.TestCase):
    def test_zip_contains_current_engine_and_only_release_files(self):
        from tools.package_release import build, FILES
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            archive = build(folder)
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(set(z.namelist()), {"PySAS-Workbench/" + name for name in FILES})
                self.assertEqual(z.read("PySAS-Workbench/pysas.py"), (ROOT / "pysas.py").read_bytes())
                self.assertFalse(any(".pysas-ui" in name for name in z.namelist()))
            checksum = (Path(folder) / "SHA256SUMS.txt").read_text().split()[0]
            self.assertEqual(checksum, hashlib.sha256(archive.read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
