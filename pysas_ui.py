"""Local PySAS workbench. Python 3.10+, standard library only."""
from __future__ import annotations
import argparse
import csv
import hashlib
import importlib.util
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from pysas import text_encoding, schedule_state, shared_work_settings, init_files, single_file_inputs
from ui_data import archive_folder, export_backup, restore_backup, duration_history, estimate_task, estimate_schedule, index_samples, remaining_work
import ui_parameters
import ui_servers
import ui_explore
from ui_logs import LogIndex
import ui_graph
import ui_task_graph
import ui_launch
import ui_projects
import ui_stream
import ui_stream_jobs
import ui_paths
import ui_storage
import windows_clipboard
from ui_support import KeepAwake, receive_upload, UPLOAD_LIMIT, launch_app_window

VERSION = "0.4.0-preview.49"
APP_DIR = Path(__file__).resolve().parent
ACTIVE = {"RUNNING", "STOPPING"}
TEXT_SUFFIXES = {".sas", ".log", ".txt", ".csv", ".tsv", ".json", ".html", ".htm", ".xml"}


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def read_text(path, limit=400_000, tail=False):
    with path.open("rb") as handle:
        sample = handle.read(min(limit, 4096))
        encoding = text_encoding(sample)
        if encoding == "utf-16":
            encoding = "utf-16-le" if sample.startswith(b"\xff\xfe") else "utf-16-be"
        size = handle.seek(0, 2)
        start = max(0, size - limit) if tail else 0
        if encoding.startswith("utf-16"):
            start -= start % 2
        handle.seek(start)
        raw = handle.read(limit)
    note = "[Showing latest output; download the complete file.]\n" if start else ""
    suffix = "\n[Preview truncated. Download the file for all content.]" if not tail and size > limit else ""
    if encoding == "utf-8-sig":
        import codecs
        if start:
            while raw and raw[0] & 0xc0 == 0x80:
                raw = raw[1:]
        try:
            text = codecs.getincrementaldecoder(encoding)().decode(raw, final=False)
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    else:
        text = raw.decode(encoding, errors="replace")
    if path.name == "console.txt":
        text = re.sub(r"(?m)^PYSAS_STAGE\|[^|]+\|", "", text)
    return note + text.lstrip("\ufeff") + suffix


def within(root, value):
    candidate = (root / value).resolve()
    if not candidate.is_relative_to(root.resolve()):
        raise ValueError("Choose a path inside the PySAS workspace.")
    return candidate


def atomic_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


class Workbench:
    def __init__(self, workspace):
        self.root = workspace.resolve()
        self.script = self.root / "pysas.py"
        if not self.script.is_file():
            raise ValueError("The workspace must contain pysas.py.")
        ui_paths.initialize(self)
        (self.root / "runner" / "inbox").mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.processes = {}
        self.commands = {}
        self.logs = LogIndex()
        self.catalog_lock = threading.RLock()
        self.catalog_cache = {}
        self.metadata_jobs = ui_explore.Jobs(self)
        self.stream_jobs = ui_stream_jobs.Jobs(self)
        self.list_cache = {}
        self.cache_loading = set()
        self.cache_generation = 0
        self.cache_errors = {}
        self.startup_error = ""
        self.cache_lock = threading.RLock()
        self.awake = KeepAwake()
        self.auto_click = None
        self.upload_lock = threading.Lock()
        self.uploading = False
        self.storage_busy = False
        self.exports = ui_storage.Exports(self)
        self.launches = ui_launch.Launches(self)
        self.cleanup_plans = {}
        for path in sorted(self.storage.glob("*.json")):
            item = read_json(path)
            if not isinstance(item, dict) or "id" not in item:
                continue
            if item.get("status") in ACTIVE:
                item["status"] = "UNKNOWN"
                item["message"] = "UI restarted; this process is no longer monitored. Check its output before rerunning."
                for task in item.get("tasks", {}).values():
                    if task.get("status") == "RUNNING":
                        task["status"] = "UNKNOWN"
            self.commands[item["id"]] = item

    def relative(self, path):
        return ui_paths.relative(self, path)

    def resolve(self, value):
        return ui_paths.resolve(self, value)

    def config(self, name):
        return self.settings / name

    def run_bases(self):
        return [(self.tasks / 'files', 'file'), (self.tasks / 'schedules', 'schedule'),
                (self.root / 'runner/runs', 'file'), (self.root / 'runs', 'schedule')]

    def run_directories(self):
        for root, kind in self.run_bases():
            if not root.is_dir(): continue
            for path in root.iterdir():
                if path.name.startswith('.') or path.is_symlink() or not path.is_dir() or not path.resolve().is_relative_to(root):
                    continue
                if self.relative(path).replace('\\', '/') not in self.legacy_moves: yield path, kind

    def run_folder(self, value):
        return ui_storage.run_folder(self.root, value, self.tasks)

    def save(self, item):
        atomic_json(self.storage / (item["id"] + ".json"), item)

    def folders(self):
        defaults = {"inputs": str(self.root), "init": str(self.root), "inbox": str(self.root / "runner" / "inbox")}
        saved = read_json(self.config("folders.json"), {})
        return {key: saved.get(key) or value for key, value in defaults.items()}

    def update_folders(self, data):
        with self.lock:
            if self.storage_busy: raise ValueError("Wait for the saved-data operation to finish.")
            if self.uploading or any(c["status"] in ACTIVE for c in self.commands.values()):
                raise ValueError("Let active commands finish and stop the watcher before changing folders.")
            settings = self.folders()
            for key in settings:
                if key in data:
                    default = self.root / "runner" / "inbox" if key == "inbox" else self.root
                    raw = str(data[key]).strip()
                    candidate = Path(raw).expanduser() if raw else default
                    if not candidate.is_absolute():
                        candidate = self.root / candidate
                    candidate = candidate.resolve()
                    if not candidate.is_dir():
                        raise ValueError("Create this folder first, then select it: " + str(candidate))
                    settings[key] = str(candidate)
            atomic_json(self.config("folders.json"), settings)
            return settings

    def update_data_locations(self, data):
        with self.lock:
            if self.processes or self.uploading or self.storage_busy or self.metadata_jobs.working() or self.stream_jobs.working() or self.launches.working():
                raise ValueError("Finish commands and stop the watcher before changing data folders.")
            paths = ui_paths.locations(self.root, data)
            for path in paths.values():
                path.mkdir(parents=True, exist_ok=True)
                probe = path / (".pysas-write-" + uuid.uuid4().hex)
                try:
                    with probe.open("xb") as stream: stream.write(b"ok")
                finally: probe.unlink(missing_ok=True)
            atomic_json(self.root / ".pysas-locations.json", {key: str(value) for key, value in paths.items()})
        return {"message": "Data folders saved. Restart PySAS to load tasks and settings from these folders. Current and existing destination data have been preserved."}

    def input_path(self, value, *, external_sas=False):
        requested = Path(value).expanduser() if external_sas else Path(value)
        path = requested.resolve() if requested.is_absolute() else self.resolve(value)
        if (external_sas and requested.is_absolute()
                and requested.suffix.casefold() == path.suffix.casefold() == '.sas'):
            return path
        roots = [self.root, self.tasks, self.settings, *(Path(p).resolve() for p in self.folders().values())]
        if not any(path.is_relative_to(root) for root in roots):
            raise ValueError("Select a file inside the workspace or a configured input folder.")
        return path

    def upload(self, query, stream, length):
        destination = query.get("target", ["inputs"])[0]
        folders = self.folders()
        if destination in {"graph", "stream"}:
            if Path(query.get("name", [""])[0]).suffix.casefold() not in {".sas", ".egp"}: raise ValueError("Graph sources must be SAS or EGP files.")
            folder = self.tasks / ("graph-sources" if destination == "graph" else "stream-sources")
            folder.mkdir(exist_ok=True)
        elif destination == "bundle":
            folder = self.code_root(query.get("code_root", [""])[0])
        elif destination in folders:
            folder = Path(folders[destination])
            if destination == "inbox":
                folder.mkdir(parents=True, exist_ok=True)
        else:
            raise ValueError("Unknown upload destination.")
        name = query.get("name", [""])[0]
        original_name = name
        if destination == "stream":
            if Path(name).name != name or "\\" in name: raise ValueError("Use a filename without folders.")
            name = uuid.uuid4().hex + Path(name).suffix.lower()
            limit = ui_stream.SOURCE_LIMIT if Path(name).suffix.lower() == ".sas" else ui_stream.EGP_LIMIT
            if length > limit: raise ValueError("Run stream accepts SAS files up to 16 MB and EGP templates up to 64 MB.")
        if destination in {"inbox", "init"} and Path(name).suffix.lower() != ".sas":
            raise ValueError("The inbox and initialization folders accept SAS files only.")
        if destination == "init" and not name.startswith("_"):
            raise ValueError("Shared initialization filenames must start with an underscore.")
        with self.upload_lock:
            with self.lock:
                if self.storage_busy: raise ValueError("Wait for the saved-data operation to finish.")
                self.uploading = True
            try:
                result = receive_upload(folder, name, stream, length)
                if destination == "graph": result["path"] = self.relative(Path(result["path"]))
                if destination == "stream":
                    try: result = ui_stream.describe(self, result["path"], original_name)
                    except BaseException:
                        (folder / name).unlink(missing_ok=True)
                        raise
                return result
            finally:
                self.uploading = False

    def parameter_settings(self):
        return {**ui_parameters.settings(self.settings), "files": ui_parameters.list_parameters(self.settings)}

    def save_parameters(self, data):
        with self.lock:
            if self.storage_busy: raise ValueError("Wait for the saved-data operation to finish.")
            result = ui_parameters.save_parameters(self.settings, data)
            atomic_json(self.config("parameters-settings.json"), {"last": result["name"], "enabled": True})
            return result

    def select_parameters(self, name):
        with self.lock:
            if self.storage_busy: raise ValueError("Wait for the saved-data operation to finish.")
            result = ui_parameters.load_parameters(self.settings, name)
            atomic_json(self.config("parameters-settings.json"), {"last": result["name"], "enabled": True})
            return result

    def bundle_settings(self):
        settings = read_json(self.config("bundle-paths.json"), {})
        return {"paths": settings.get("paths", [])[:10], "last": settings.get("last", "")}

    def code_root(self, value):
        root = Path(str(value).strip()).expanduser() if value else self.root
        if not root.is_absolute():
            root = self.root / root
        root = root.resolve()
        if not root.is_dir():
            raise ValueError("Code folder does not exist: " + str(root))
        return root

    def update_bundle_paths(self, data):
        operation = data.get("operation", "save")
        if operation not in {"save", "remove"}:
            raise ValueError("Unknown saved-path action.")
        with self.lock:
            if self.storage_busy and not self.exports.working(): raise ValueError("Wait for the saved-data operation to finish.")
            settings = self.bundle_settings()
            if operation == "save":
                path = str(self.code_root(data.get("path")))
                settings["paths"] = [path] + [p for p in settings["paths"] if os.path.normcase(p) != os.path.normcase(path)][:9]
                settings["last"] = path
            else:
                path = str(data.get("path", ""))
                settings["paths"] = [p for p in settings["paths"] if p != path]
                if settings["last"] == path:
                    settings["last"] = ""
            atomic_json(self.config("bundle-paths.json"), settings)
            return settings

    def shared_work(self):
        return shared_work_settings(read_json(self.config("shared-work.json"), {}))

    def update_shared_work(self, data):
        settings = shared_work_settings(data)
        with self.lock:
            if self.storage_busy: raise ValueError("Wait for the saved-data operation to finish.")
            atomic_json(self.config("shared-work.json"), settings)
        return settings

    def preferences(self):
        saved = read_json(self.config("preferences.json"), {})
        return {"default_egp": saved.get("default_egp", ""), "default_lib": saved.get("default_lib", ""),
                "watcher": saved.get("watcher", {"workers": 2, "poll": 2, "auto_start": False})}

    def update_preferences(self, data):
        with self.lock:
            value = self.preferences()
            for field, suffix in (("default_egp", ".egp"), ("default_lib", ".sas")):
                if field in data:
                    selected = str(data[field]).strip()
                    if selected:
                        path = self.input_path(selected)
                        if not path.is_file() or path.suffix.lower() != suffix:
                            raise ValueError("Choose an existing " + suffix + " file.")
                        selected = str(path)
                    value[field] = selected
            if "watcher" in data:
                watcher = data["watcher"]
                if not isinstance(watcher, dict): raise ValueError("Invalid watcher settings.")
                workers, poll = int(watcher.get("workers") or 2), float(watcher.get("poll") or 2)
                if not 1 <= workers <= 32 or not 0.5 <= poll <= 60:
                    raise ValueError("Use 1–32 workers and a 0.5–60 second polling interval.")
                clean = dict(workers=workers, poll=poll, tables=watcher.get("tables") is True,
                             auto_start=watcher.get("auto_start") is True)
                for field, suffix in (("template", ".egp"), ("lib", ".sas")):
                    selected = str(watcher.get(field) or "").strip()
                    if selected:
                        path = self.input_path(selected)
                        if not path.is_file() or path.suffix.lower() != suffix:
                            raise ValueError("Choose an existing " + suffix + " file.")
                        selected = str(path)
                    clean[field] = selected
                value["watcher"] = clean
            atomic_json(self.config("preferences.json"), value)
            return value

    def start_saved_watcher(self):
        watcher = self.preferences()["watcher"]
        if watcher.get("auto_start") is not True: return
        try:
            self.launch({**watcher, "action": "watch"})
        except (ValueError, OSError) as exc:
            self.startup_error = "Watcher did not start: " + str(exc)

    def server_template(self, value=""):
        value = value or self.preferences()["default_egp"]
        if value: return str(self.input_path(value))
        # Reuse the last working connection, then the only available project.
        for command in sorted(self.commands.values(), key=lambda c:c.get("started", 0), reverse=True):
            if command.get("status") not in {"SUCCESS", "PARTIAL"}: continue
            args = command.get("args", [])
            for flag in ("--template", "--project"):
                if flag in args and args.index(flag) + 1 < len(args):
                    candidate = self.input_path(args[args.index(flag)+1])
                    if candidate.is_file(): return str(candidate)
        projects = sorted(Path(self.folders()["inputs"]).glob("*.egp"))
        if len(projects) == 1: return str(projects[0].resolve())
        raise ValueError("Auto connection needs one EGP in the input folder or a previously successful run. Choose a connection once if you use several servers.")

    def run_initialization(self, data):
        mode = data.get("initialization_mode") or "default"
        if mode not in {"default", "shared", "override"}:
            raise ValueError("Choose shared initialization or a single-file override.")
        if mode == "shared": return None
        value = data.get("lib") or (self.preferences()["default_lib"] if mode == "default" else "")
        if mode == "override" and not value:
            raise ValueError("Select the initialization override file, or choose shared initialization.")
        path = self.input_path(value) if value else None
        if path and (not path.is_file() or path.suffix.casefold() != ".sas"):
            raise ValueError("The initialization override must be an existing .sas file.")
        return path

    def prepare_run(self, data):
        """Validate the actual Run form using the standalone engine's resolver."""
        value = data.get("program")
        if not value: raise ValueError("Select a SAS program to see its execution plan.")
        source = self.input_path(value)
        if not source.is_file() or source.suffix.casefold() != ".sas":
            raise ValueError("Select an existing SAS program.")
        folders = self.folders()
        for key in ("init", "inbox"):
            if not Path(folders[key]).is_dir():
                raise ValueError("The configured " + key + " folder is unavailable.")
        name, text = None, None
        if data.get("use_parameters") is True:
            name = ui_parameters.parameter_name(data.get("parameters_name") or "_cases.sas")
            text = ui_parameters.parameter_text(data.get("parameters_text"))
            if not text.strip(): raise ValueError("Enter parameter code, or turn off parameters for this run.")
        return single_file_inputs(source, self.run_initialization(data), Path(folders["init"]), Path(folders["inbox"]),
                                  parameter_text=text, parameter_name=name)

    def run_plan(self, data):
        return self.prepare_run(data)["plan"]

    def arguments(self, data):
        action = data.get("action", "")
        choices = {
            "server-refresh": ["runner", "run"],
            "run": ["runner", "run"], "watch": ["runner", "watch"],
            "schedule": ["schedule"], "continue": ["schedule", "continue"],
            "bundle-pack": ["bundle", "pack"], "bundle-verify": ["bundle", "verify"],
            "bundle-unpack": ["bundle", "unpack"], "egp-inspect": ["egp", "inspect"],
            "egp-extract": ["egp", "extract"], "egp-pack": ["egp", "pack"],
        }
        if action not in choices:
            raise ValueError("Unknown command.")
        if action in {"run", "watch", "schedule", "continue", "server-refresh"} and os.name != "nt":
            raise ValueError("SAS execution requires Windows and SAS Enterprise Guide. File tools and history work here.")
        data = dict(data)
        if action == "schedule" and data.get("_graph_plan"):
            plan = within(self.storage / "graph-plans", data["_graph_plan"])
            if not plan.is_file(): raise ValueError("Graph launch plan is missing.")
            workers = int(data.get("workers", 10))
            if not 1 <= workers <= 32: raise ValueError("Workers must be between 1 and 32.")
            return "schedule", ["graph", "run", str(plan), "--workers", str(workers), "--no-notify"]
        if action == "continue" and (self.input_path(data.get("run_dir", "")) / "graph.json").is_file():
            workers = int(data.get("workers", 10))
            if not 1 <= workers <= 32: raise ValueError("Workers must be between 1 and 32.")
            return "continue", ["graph", "continue", str(self.input_path(data['run_dir'])), "--workers", str(workers), "--no-notify"]
        if action == "server-refresh":
            ui_servers.library_filter(data.get("libraries", ""))
            data["template"] = self.server_template(data.get("template", ""))
            if len(str(data.get("label", ""))) > 100:
                raise ValueError("Connection names must be 100 characters or fewer.")
        folders = self.folders()
        preferences = self.preferences()
        if action in {"run", "watch", "schedule"}:
            field = "project" if action == "schedule" else "template"
            if not data.get(field) and preferences["default_egp"]:
                data[field] = preferences["default_egp"]
            if action == "watch" and not data.get("lib"):
                data["lib"] = preferences["default_lib"]
        if action == "run":
            override = self.run_initialization(data)
            data["lib"] = str(override) if override else ""
        project_field = "template" if action in {"run", "watch", "egp-pack"} else "project"
        if action in {"run", "watch", "schedule", "egp-pack", "egp-inspect", "egp-extract"} and not data.get(project_field) and Path(folders["inputs"]) != self.root:
            projects = sorted(Path(folders["inputs"]).glob("*.egp"))
            if len(projects) != 1:
                raise ValueError("Select an EGP project from the input folder.")
            data[project_field] = str(projects[0])
        args = choices[action].copy()
        if action in {"run", "watch", "server-refresh"}:
            init_dir = Path(folders["init"])
            if action == "server-refresh" and data.get("use_init") is False:
                init_dir = self.storage / "empty-init"
                init_dir.mkdir(exist_ok=True)
                data.pop("lib", None)
            if not init_dir.is_dir():
                raise ValueError("The configured initialization folder is unavailable.")
            args.extend(["--init-dir", str(init_dir)])
        if action in {"run", "watch"}:
            args.extend(["--inbox", folders["inbox"]])
        file_root = self.code_root(data.get("code_root")) if action.startswith("bundle-") else self.root
        if action.startswith("bundle-") and data.get("code_root"):
            args.extend(["--root", str(file_root)])
        required = {"run": "program", "continue": "run_dir", "egp-pack": "source"}
        if action in required:
            value = str(data.get(required[action], "")).strip()
            if not value:
                raise ValueError("Select " + required[action].replace("_", " ") + ".")
            path = self.input_path(value)
            if not path.exists():
                raise ValueError("The selected path no longer exists.")
            if action=="continue" and (path/"task-graph-plan.json").is_file():raise ValueError("This is a graph run. Use Run again or Run this task only; Excel schedule continuation is separate.")
            args.append(str(path))
        if action in {"egp-inspect", "egp-extract"} and data.get("project"):
            args.append(str(self.input_path(data["project"])))
        allowed = {
            "server-refresh": ["template", "lib"],
            "run": ["template", "lib"], "watch": ["template", "lib"],
            "schedule": ["workbook", "project"], "continue": [],
            "bundle-pack": ["output"], "bundle-verify": ["bundle"],
            "bundle-unpack": ["bundle"], "egp-inspect": [],
            "egp-extract": ["output"], "egp-pack": ["template", "output"],
        }
        for field in allowed[action]:
            if data.get(field):
                path = within(file_root, str(data[field]).strip()) if action.startswith("bundle-") or field == "output" else self.input_path(str(data[field]).strip())
                if field != "output" and not path.is_file():
                    raise ValueError("File not found: " + str(data[field]))
                if field == "output":
                    protected = {self.script, APP_DIR / "pysas_ui.py", APP_DIR / "ui_worker.py"}
                    if path in protected or path == self.storage or self.storage in path.parents or path.suffix.lower() in {".py", ".js", ".css", ".bat", ".cmd", ".exe", ".dll", ".ps1"}:
                        raise ValueError("Choose an output path outside application files.")
                args.extend(["--" + field, str(path)])
        if action in {"watch", "schedule", "continue"}:
            workers = int(data.get("workers") or (2 if action == "watch" else 10))
            if not 1 <= workers <= 32:
                raise ValueError("Workers must be between 1 and 32.")
            args.extend(["--workers", str(workers)])
        if action == "watch":
            poll = float(data.get("poll") or 2)
            if not 0.5 <= poll <= 60:
                raise ValueError("Polling interval must be between 0.5 and 60 seconds.")
            args.extend(["--poll", str(poll)])
        if action in {"run", "watch"} and data.get("tables"):
            args.append("--tables")
        if action in {"run", "watch", "schedule", "continue", "server-refresh"}:
            args.append("--no-notify")
        if action == "bundle-pack" and data.get("recursive"):
            args.append("--recursive")
        return action, args

    def launch(self, data, *, stream_prepared=None, graph_prepared=None, reserved_id=None, graph_continuation=None):
        data = dict(data)
        if data.get('action')=='task-graph' and graph_prepared is None:
            if not reserved_id:return self.launches.start(data)
            if os.name!='nt':raise ValueError('SAS execution requires Windows with Enterprise Guide.')
            if self.launches.cancelled(reserved_id):raise InterruptedError('Cancelled before submission.')
            # EGP program extraction owns its short upload reservation. Do not
            # hold that non-reentrant lock while calling the source refresher.
            if not graph_continuation:
                graph_inputs=ui_task_graph.execution_document(self,data.get('graph'),data.get('task_id'),task_ids=data.get('task_ids'),graph_path=data.get('graph_path'))
            with self.upload_lock:
                with self.lock:
                    if self.storage_busy:raise ValueError('Wait for the saved-data operation to finish.')
                    if getattr(self,'closing',False) and not reserved_id:raise ValueError('PySAS is closing.')
                    self.uploading=True
                    graph_started=self.commands.get(reserved_id,{}).get('started',time.time())
                prepared=None
                try:
                    cancelled=lambda:self.launches.cancelled(reserved_id)
                    progress=lambda text:self.launches.progress(reserved_id,text)
                    if graph_continuation:
                        prepared=ui_task_graph.prepare_continuation(self,graph_continuation,graph_started,cancelled,progress)
                    else:
                        prepared=ui_task_graph.prepare(self,data.get('graph'),data.get('task_id'),task_ids=data.get('task_ids'),graph_path=data.get('graph_path'),
                            cancelled=cancelled,progress=progress,started=graph_started,prepared_graph=graph_inputs)
                    return self.launch(data,graph_prepared=prepared,reserved_id=reserved_id)
                except BaseException:
                    if prepared and not any(c.get('path')==self.relative(prepared[0]) for c in self.commands.values()):shutil.rmtree(prepared[0])
                    raise
                finally:self.uploading=False
        if data.get("action") == "stream" and stream_prepared is None:
            if os.name != "nt": raise ValueError("SAS execution requires Windows with Enterprise Guide.")
            # Snapshot/estimate outside the status lock, even on slow input/data disks.
            # The upload reservation prevents backups/folder changes during preparation.
            with self.upload_lock:
                with self.lock:
                    if self.storage_busy: raise ValueError("Wait for the saved-data operation to finish.")
                    if getattr(self, "closing", False) and not reserved_id: raise ValueError("PySAS is closing and finishing its active jobs.")
                    self.uploading = True
                prepared = None
                try:
                    prepared = ui_stream.prepare(self, data.get("stream"))
                    return self.launch(data, stream_prepared=prepared, reserved_id=reserved_id)
                except BaseException:
                    if prepared and not any(c.get("path") == self.relative(prepared[0]) for c in self.commands.values()):
                        shutil.rmtree(prepared[0])
                    raise
                finally:
                    self.uploading = False
        if data.get("action") == "server-refresh":
            level = data.get("level") or ("libraries" if data.get("libraries_only") else "full")
            if level not in {"libraries", "tables", "columns", "full", "preview"}: raise ValueError("Unknown metadata level.")
            data["level"] = level
            if data.get("parent_snapshot"):
                parent = self.commands.get(data["parent_snapshot"], {}).get("server", {})
                catalog = self.server_catalog(data["parent_snapshot"])
                libraries = ui_servers.library_filter(data.get("libraries", ""))
                if any(name not in {l["name"] for l in catalog["libraries"]} for name in libraries):
                    raise ValueError("Choose a library from this saved connection.")
                if level in {"columns", "preview"} and (len(libraries) != 1 or not any(t["libname"] == libraries[0] and t["name"] == data.get("table") for t in catalog["tables"])):
                    raise ValueError("Choose a table from this saved connection.")
                data.update({k: parent.get(k) for k in ("template", "lib", "label", "use_init")})
            elif level in {"columns", "preview"}: raise ValueError("Choose a table in a saved snapshot first.")
            data["template"] = self.server_template(data.get("template", ""))
            if level == "preview":
                data["_query"] = ui_explore.request(catalog, libraries[0], data["table"], data.get("limit", 100), data.get("filters"), data.get("join", "AND"))
        stream = data.get("action") == "stream"
        task_graph = data.get('action')=='task-graph'
        if stream or task_graph:
            if os.name != "nt": raise ValueError("SAS execution requires Windows with Enterprise Guide.")
            action, args = data['action'], []
        else:
            action, args = self.arguments(data)
        script = self.script
        # Reading source files must not hold the status/clock lock on slow disks.
        run_plan = self.run_plan(data) if action == "run" else None
        with self.lock:
            if run_plan is not None and data.get("plan_revision") and data["plan_revision"] != run_plan["revision"]:
                raise ValueError("The execution plan changed. Review the updated file list and run again; no code was submitted.")
            if self.storage_busy and not self.exports.working():
                raise ValueError("Wait for the saved-data operation to finish before starting another command.")
            if getattr(self, "closing", False) and not reserved_id:
                raise ValueError("PySAS is closing and finishing its active jobs.")
            if action == "watch" and any(c["id"] != reserved_id and c["action"] == "watch" and c["status"] in ACTIVE for c in self.commands.values()):
                raise ValueError("The watcher is already running in this workbench.")
            if data.get("graph_id") and any(c["id"] != reserved_id and c.get("graph_id") == data["graph_id"] and c["status"] in ACTIVE for c in self.commands.values()):
                raise ValueError("This graph is already running. Stop it or wait for it to finish.")
            if task_graph:
                graph_folder, graph_document, graph_manifest = graph_prepared
                graph_scope = graph_manifest.get('selected_task_ids')
                graph_path = graph_manifest.get('graph_path', [])
                task_paths = [task['node_path'] for task in graph_manifest['tasks'] if task.get('kind') != 'graph' and 'reused_elapsed' not in task]
                if ui_task_graph.conflicts(self.commands.values(), graph_document['id'], graph_scope, reserved_id,
                                           graph_path=graph_path, task_paths=task_paths):
                    raise ValueError('One of these tasks is already running, preparing, or queued in another run.')
            if action.startswith('bundle-'):
                bundle_root = str(self.code_root(data.get('code_root')))
                if any(c['id'] != reserved_id and c.get('action','').startswith('bundle-') and c.get('status') in ACTIVE and os.path.normcase(c.get('code_root') or str(self.root)) == os.path.normcase(bundle_root) for c in self.commands.values()):
                    raise ValueError('This project folder already has an active bundle operation. Wait for it to finish.')
            display_name = self.display_name(data.get("display_name", ""))
            if stream:
                stream_folder, stream_document, stream_estimate = stream_prepared
                display_name = stream_document["name"]
                args = [str(stream_folder)]
            if task_graph:
                display_name=self.display_name(data.get('display_name','')) or graph_document['name'];args=[str(graph_folder)]
            if reserved_id and self.launches.cancelled(reserved_id): raise InterruptedError('Cancelled before submission.')
            identifier = reserved_id or uuid.uuid4().hex
            reserved = self.commands.get(identifier, {})
            item = {"id": identifier, "action": action, "args": list(args),
                    "name": data.get("program") or data.get("workbook") or data.get("run_dir") or action.replace("-", " "),
                    "code_root": str(self.code_root(data.get("code_root"))) if action.startswith("bundle-") else None,
                    "started": time.time(), "finished": None, "status": "RUNNING", "tasks": {}, "message": "",
                    "can_cancel_file": True}
            if reserved:
                item.update(started=reserved['started'], launch_request=reserved.get('launch_request'), preparing=False)
            item["graph_id"] = data.get("graph_id")
            if task_graph:
                item.update(graph_id=graph_document['id'], graph_task_id=data.get('task_id'), graph_task_ids=graph_scope,
                            graph_run_path=graph_path, workers=graph_manifest['workers'])
            item["default_name"] = item["name"]
            if task_graph:item['default_name']=graph_document['name']
            item["display_name"] = display_name
            if display_name: item["name"] = display_name
            if stream:
                item.update(path=self.relative(stream_folder), estimate=stream_estimate,
                            run_log=self.relative(stream_folder / "run.log"))
                item["tasks"]["stream"] = dict(key="stream", name=display_name, kind="stream", status="RUNNING",
                    path=item["path"], started=item["started"], estimate=stream_estimate, can_cancel_file=True)
            if task_graph:
                item.update(path=self.relative(graph_folder),run_log=self.relative(graph_folder/'run.log'))
                for field in ('graph_snapshot_from', 'graph_card_scope', 'elapsed_base', 'parts'):
                    if field in reserved:item[field]=reserved[field]
                for task in graph_manifest['tasks']:
                    reused='reused_elapsed' in task
                    item['tasks'][task['task_id']]={**task,'key':task['task_id'],'name':task['program'],'kind':task.get('kind','task'),
                        'status':'SUCCESS' if reused else 'PENDING','started':None,'elapsed':task.get('reused_elapsed',0),
                        'path':self.relative(graph_folder/task['path']),'can_cancel_file':not reused}
                    if task.get('parent_id')==graph_manifest.get('root_parent'):
                        item['tasks'][task['task_id']]['parent_id']=None
            if action == "continue":
                previous = self.input_path(data["run_dir"])
                item["resume_path"] = self.relative(previous)
                if (previous / "graph.json").is_file():
                    associated = sorted((c for c in self.commands.values() if c.get("graph_id") and c.get("path") == item["resume_path"]),
                                        key=lambda c: c["started"], reverse=True)
                    item["graph_id"] = associated[0]["graph_id"] if associated else read_json(previous / "graph.json", {}).get("id")
                display_name = read_json(previous / "run-display.json", {}).get("name", "") or self.display_name(data.get("display_name", ""))
                item["display_name"] = display_name
                if display_name: item["name"] = display_name
                item["elapsed_base"] = schedule_state(previous).get("elapsed", 0)
                if previous in ui_storage.protected_runs(self, exclude=reserved_id) or self.exports.protects(previous): raise ValueError("This schedule is running or its ZIP is being prepared.")
                if not (previous / "schedule_state.json").is_file():
                    saved = sorted((c for c in self.commands.values() if c.get("path") == item["resume_path"] and c.get("elapsed") is not None), key=lambda c:c["started"], reverse=True)
                    if saved:
                        item["elapsed_base"] = saved[0]["elapsed"]
                        args.extend(["--prior-elapsed", str(saved[0]["elapsed"])]); item["args"] = list(args)
            if action == "server-refresh":
                token = identifier[:12]
                libraries = ui_servers.library_filter(data.get("libraries", ""))
                template = str(self.input_path(data["template"]))
                label = str(data.get("label", "")).strip() or Path(template).stem
                source = self.storage / "artifacts" / identifier / "server_catalog.sas"
                source.parent.mkdir(parents=True, exist_ok=True)
                level = data["level"]
                query = None
                if level == "preview":
                    query = data["_query"]
                    code = ui_explore.sample_code(token, query)
                else:
                    code = ui_servers.columns_code(token, libraries[0], data["table"]) if level == "columns" else ui_servers.catalog_code(token, libraries, level == "libraries")
                source.write_text(code, encoding="utf-8")
                args.append(str(source))
                item["args"] = list(args)
                item["name"] = "Refresh server · " + label
                item["server"] = {"token": token, "label": label, "template": template,
                                  "libraries": libraries, "lib": str(data.get("lib") or ""), "libraries_only": level == "libraries",
                                  "level": level, "table": data.get("table", ""), "use_init": data.get("use_init") is not False,
                                  "parent_snapshot": data.get("parent_snapshot")}
                if query:
                    item["server"]["query"] = query
                    item["name"] = "Preview · " + query["library"] + "." + query["table"]
                context = [template, item["server"]["lib"], item["server"]["use_init"], self.folders()["init"], self.shared_work() if item["server"]["use_init"] else {}]
                item["server"]["connection"] = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
                if level == "preview" and parent.get("connection") and parent["connection"] != item["server"]["connection"]:
                    raise ValueError("Connection initialization or shared WORK settings changed. Refresh libraries, tables and columns before previewing.")
            if action == "run":
                item["execution_plan"] = run_plan
                args.extend(["--expected-plan", run_plan["revision"]])
                item["args"] = list(args)
                enabled = data.get("use_parameters") is True
                if enabled:
                    name = ui_parameters.parameter_name(data.get("parameters_name") or "_cases.sas")
                    text = ui_parameters.parameter_text(data.get("parameters_text"))
                    if not text.strip():
                        raise ValueError("Enter parameter code, or turn off parameters for this run.")
                    snapshot = self.storage / "artifacts" / identifier / name
                    snapshot.parent.mkdir(parents=True, exist_ok=True)
                    snapshot.write_text(text, encoding="utf-8")
                    args.extend(["--parameters", str(snapshot)])
                    item["args"] = list(args)
                    item["parameters"] = {"name": name, "path": self.relative(snapshot)}
                    last = next((saved for saved in ui_parameters.list_parameters(self.settings) if saved.casefold() == name.casefold()), "")
                else:
                    last = ui_parameters.settings(self.settings)["last"]
                atomic_json(self.config("parameters-settings.json"), {"last": last, "enabled": enabled and bool(last)})
            if action.startswith("bundle-"):
                root = self.code_root(data.get("code_root"))
                item["artifact"] = str(within(root, str(data.get("output" if action == "bundle-pack" else "bundle") or "codebase.sasbundle.txt")))
                item['project_id'] = ui_projects.record(self, str(root), **({"output": data.get('output') or 'codebase.sasbundle.txt', "recursive": bool(data.get('recursive'))} if action=='bundle-pack' else {}))
            env = os.environ.copy()
            env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
            env.pop("PYSAS_LIVE_LOG", None)
            shared = self.shared_work()
            env.pop("PYSAS_SHARED_WORK_PATH", None)
            env.pop("PYSAS_SHARED_WORK_LIBREF", None)
            if shared["enabled"] and action in {"run", "watch", "schedule", "continue", "server-refresh"} and not (action == "server-refresh" and data.get("use_init") is False):
                env["PYSAS_SHARED_WORK_PATH"] = shared["path"]
                env["PYSAS_SHARED_WORK_LIBREF"] = shared["libref"]
                item["shared_work"] = shared
            isolation = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
            if os.name == "nt" and action in {"run", "watch", "schedule", "continue", "server-refresh"}:
                # Keep the same console semantics as terminal Python, without a visible window.
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = subprocess.SW_HIDE
                isolation = {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": startup}
                env["PYSAS_UI_CONSOLE"] = "1"
            else:
                env.pop("PYSAS_UI_CONSOLE", None)
            control_path = self.storage / (identifier + ".stop")
            env["PYSAS_UI_CONTROL_FILE"] = str(control_path)
            item["control_file"] = str(control_path)
            if action in {"schedule", "continue"}:
                args.extend(["--cancel-file", str(control_path)])
            python = str(Path(sys.executable).with_name("python.exe")) if os.name == "nt" else sys.executable
            event_path = self.storage / (identifier + ".events.jsonl")
            event_path.touch()
            env["PYSAS_UI_EVENTS"] = str(event_path)
            env["PYSAS_RUNS_DIR"] = str(self.tasks)
            env.pop("PYSAS_UI_LEGACY_ROOT", None)
            # Neither normal output nor events depend on the HTTP/history reader.
            with (self.storage / (identifier + ".txt")).open("ab", buffering=0) as output:
                command = [python, "-u", str(APP_DIR / ('graph_worker.py' if task_graph else 'stream_worker.py')), *args] if stream or task_graph else [python, "-u", str(APP_DIR / "ui_worker.py"), str(script), *args]
                try:
                    process = subprocess.Popen(command,
                                               cwd=self.root, stdin=None, stdout=output,
                                               stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env, **isolation)
                except OSError as exc:
                    if stream:
                        item.update(status="FAILED", finished=time.time(), elapsed=0, message="Could not start stream worker: " + str(exc))
                        item["tasks"]["stream"].update(status="FAILED", elapsed=0, message=item["message"])
                        self.commands[identifier] = item; self.save(item)
                        (stream_folder / "status.txt").write_text("source=" + display_name + "\nstatus=FAILED\nelapsed_seconds=0\n", encoding="utf-8")
                        (stream_folder / "run.log").write_text("ERROR: " + item["message"] + "\n", encoding="utf-8")
                    raise
            self.commands[identifier] = item
            self.processes[identifier] = process
            try:
                self.save(item)
            except OSError as exc:
                item["message"] = "UI history could not be saved: " + str(exc)
            threading.Thread(target=self.monitor_worker, args=(identifier, process, event_path), daemon=True).start()
            if action.startswith("bundle-"):
                try:
                    self.update_bundle_paths({"path": item["code_root"]})
                except OSError as exc:
                    item["message"] = "Bundle folder preference could not be saved: " + str(exc)
            return {"id": identifier}

    def event(self, item, event):
        kind = event.get("event")
        if kind == "egp-result":
            result = event["result"]
            item["path"] = self.relative(result["path"])
            item["egp_result"] = {key: result[key] for key in ("programs", "flows", "warnings")}
            item["message"] = f"Extracted {result['programs']} programs in {result['flows']} process-flow folders. {len(result['warnings'])} extraction warnings; inspect the console for details."
        elif kind == "stream-result":
            item.update(path=self.relative(event["path"]), stream_status=event["status"], message=event["message"], elapsed=event["elapsed"])
            item["run_log"] = self.relative(Path(event["path"]) / "run.log")
        elif kind=='graph-result':
            item.update(path=self.relative(event['path']),graph_status=event['status'],message=event['message'],graph_elapsed=event['elapsed'],elapsed=event['elapsed'])
            item['run_log']=self.relative(Path(event['path'])/'run.log')
        elif kind == "bundle-result":
            item["bundle_result"] = event["result"]
        elif kind == "schedule-state":
            record = event["schedule_state"]
            item["path"] = self.relative(event["path"])
            item["parts"] = len(record["attempts"])
            item["timing_estimated"] = any(a.get("estimated") for a in record["attempts"])
            attempt = record["attempts"][-1]
            if attempt["status"] == "RUNNING":
                item["elapsed_base"] = record["elapsed"]
                item["started"] = attempt["started"]
            else:
                item["schedule_elapsed"] = record["elapsed"]
                item["elapsed"] = record["elapsed"]
        elif kind == "worker":
            item["runtime"] = {k: v for k, v in event.items() if k != "event"}
        elif kind == "plan":
            for task in event["tasks"]:
                key = task["task_id"]
                if key not in item["tasks"]:
                    item["tasks"][key] = {"key": key, "name": task["program"], "kind": "task",
                        "status": ("SKIPPED_SUCCESS" if task.get("skip") else "ALWAYS_RUN_DEFINITION") if task.get("always_run") else "PENDING",
                        "message": "Will be skipped after dependencies complete" if task.get("skip") and not task.get("always_run") else "",
                        "depends_on": task.get("depends_on", []), "started": None, "elapsed": 0,
                        "skip": task.get("skip", False), "always_run": task.get("always_run", False),
                        "section": task.get("section", ""), "row_start": task.get("row_start"), "row_end": task.get("row_end")}
        elif kind in {"start", "finish"}:
            key = event["key"]
            task = item["tasks"].setdefault(key, {"key": key})
            task["can_cancel_file"] = item.get("can_cancel_file", True)
            task.update({k: v for k, v in event.items() if k not in {"event", "time", "path"}})
            if event.get("path"):
                task["path"] = self.relative(event["path"])
                if item.get("action") == "run":
                    run_log = Path(event["path"]) / "run.log"
                    if run_log.is_file(): item["run_log"] = self.relative(run_log)
            if kind == "start":
                task.update(status="CANCELLING" if item.get("status") == "STOPPING" and item.get("action") != "watch" else "RUNNING", started=event["time"])
                task["message"] = "Stopping…" if task["status"] == "CANCELLING" else ""
            else:
                task["finished"] = event["time"]
                if task.get("path"):
                    try:
                        from ui_data import safe_files
                        for log in safe_files(self.resolve(task["path"])):
                            if log.suffix.lower()==".log": self.logs.status(log)
                    except (OSError, ValueError): pass
                task["elapsed"] = event.get("elapsed", max(0, event["time"] - (task.get("started") or event["time"])))
        elif kind == "progress":
            task = item["tasks"].get(event["key"])
            if task is not None:
                task.update(phase=event["phase"], progress=event["progress"], phase_started=event["time"])
                if event.get("path"):
                    task["path"] = self.relative(event["path"])
        elif kind == "location":
            task = item["tasks"].get(event["key"])
            if task is not None:
                task["path"] = self.relative(event["path"])
        elif kind == "summary":
            item["path"] = self.relative(event["path"])
            schedule_log = Path(event["path"]) / "schedule.log"
            if schedule_log.is_file():
                item["schedule_log"] = self.relative(schedule_log)
            for result in event["tasks"]:
                task = item["tasks"].setdefault(result["task_id"], {"key": result["task_id"], "name": result["program"]})
                task.update({field: result[field] for field in ("section", "row_start", "row_end") if field in result})
                task.update(status=result["status"], elapsed=result.get("elapsed", 0), message=result.get("message", ""))
                if result.get("task_dir"):
                    task["path"] = self.relative(result["task_dir"])
        item["updated"] = event.get("time", time.time())
        self.save_run_name(item)
        self.save(item)

    def monitor_worker(self, identifier, process, event_path):
        """Tail complete events; process exit, never inherited-file EOF, ends a run."""
        pending = ""
        try:
            with event_path.open(encoding="utf-8", errors="replace") as events:
                while True:
                    exited = process.poll() is not None
                    chunk = events.read(65536)
                    pending += chunk
                    lines = pending.split("\n")
                    pending = lines.pop()
                    for line in lines:
                        try:
                            event = json.loads(line)
                            with self.lock:
                                self.event(self.commands[identifier], event)
                        except (ValueError, KeyError, OSError) as exc:
                            # A history write failure cannot terminate observation or SAS.
                            with self.lock:
                                self.commands[identifier]["message"] = "UI history update failed: " + str(exc)
                    if exited and not chunk:
                        break
                    if not chunk:
                        time.sleep(.1)
        except OSError as exc:
            with self.lock:
                self.commands[identifier]["message"] = "UI event file could not be read: " + str(exc)
        finally:
            self.complete_worker(identifier, process)

    def complete_worker(self, identifier, process):
        rc = process.wait()
        item = self.commands[identifier]
        snapshot_status = None
        if item["action"] == "server-refresh" and item["server"].get("level") == "preview":
            try:
                task = next(t for t in item["tasks"].values() if t.get("path"))
                result = ui_explore.read_sample(self.resolve(task["path"]), item["server"]["token"], item["server"]["query"])
                result.update(captured=time.time(),partial=rc != 0 or task.get("status") != "SUCCESS")
                target = self.storage / "artifacts" / identifier / "table-preview.json"
                atomic_json(target, result)
                csv_path = target.with_suffix(".csv")
                ui_explore.write_csv(csv_path, [c["name"] for c in result["columns"]], result["rows"])
                item["server"].update(sample=self.relative(target), sample_csv=self.relative(csv_path))
                snapshot_status = "PARTIAL" if result["partial"] else "SUCCESS"
                item["message"] = f"Saved {len(result['rows'])} preview rows. This is a bounded result, not a full-table export."
            except (OSError, ValueError, StopIteration) as exc:
                rc = 1
                item["message"] = "Table preview failed: " + (str(exc) or "No result was returned.")
        elif item["action"] == "server-refresh":
            try:
                task = next(t for t in item["tasks"].values() if t.get("path") and t.get("status") in {"SUCCESS", "SAS_ERROR", "FAILED"})
                catalog = ui_servers.read_catalog(self.resolve(task["path"]), item["server"]["token"])
                if rc != 0 or task.get("status") != "SUCCESS":
                    catalog["partial"] = True
                    catalog["issues"].append({"scope": "columns" if item["server"].get("level") == "columns" else "library" if len(item["server"]["libraries"]) == 1 else "snapshot", "libname": item["server"]["libraries"][0] if len(item["server"]["libraries"]) == 1 else "", "name": item["server"].get("table", ""), "message": "SAS or Enterprise Guide reported errors. Readable metadata was retained; inspect the refresh log."})
                    for library in catalog["libraries"]:
                        library["incomplete"] = True
                catalog = self.store_server_catalog(item, catalog)
                snapshot_status = "PARTIAL" if catalog["partial"] else "SUCCESS"
                item["server"]["partial"] = catalog["partial"]
                item["message"] = f"{'Partial snapshot' if catalog['partial'] else 'Snapshot'} saved: {len(catalog['libraries'])} libraries, {len(catalog['tables'])} tables and views." + (f" {len(catalog['issues'])} skipped-item or refresh warnings; see Servers." if catalog["issues"] else "")
            except (OSError, ValueError, StopIteration) as exc:
                rc = 1
                snapshot_status = None
                item["message"] = "Server snapshot failed: " + (str(exc) or "No readable metadata run was returned.")
        with self.lock:
            item = self.commands[identifier]
            item["finished"] = time.time()
            item["updated"] = item["finished"]
            item["elapsed"] = item.get("schedule_elapsed", item.get("graph_elapsed", item.get("elapsed_base", 0) + item["finished"] - item["started"]))
            item["exit_code"] = rc
            if rc == 0 and item["action"].startswith("bundle-") and item.get("artifact"):
                source = within(Path(item["code_root"]), item["artifact"])
                target = self.storage / "artifacts" / identifier / source.name
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
                    item["download"] = str(target.relative_to(self.storage / "artifacts"))
                except OSError as exc:
                    item["message"] = "Bundle created, but download copy failed: " + str(exc)
            item["status"] = "STOPPED" if item["status"] == "STOPPING" and rc in {0, 130} else ("SUCCESS" if rc == 0 else "FAILED")
            if snapshot_status:
                item["status"] = snapshot_status
            if item["action"] == "stream" and item.get("stream_status"):
                item["status"] = item["stream_status"]
            elif item["action"] == "stream":
                # An abrupt worker failure must not leave a successful/forever-running stream.
                item["status"] = "FAILED"
                item["message"] = "Stream worker ended without a final result. Inspect Command console for the error."
                folder = self.resolve(item["path"])
                try:
                    with (folder / "run.log").open("a", encoding="utf-8") as log:
                        log.write("\nERROR: " + item["message"] + "\n")
                    (folder / "status.txt").write_text("source=" + item["name"] + "\nstatus=FAILED\nelapsed_seconds=" + str(item["elapsed"]) + "\n", encoding="utf-8")
                except OSError as exc:
                    item["message"] += " Could not save failure log: " + str(exc)
                item["tasks"]["stream"].update(status="FAILED", elapsed=item["elapsed"], message=item["message"])
            if item['action']=='task-graph':
                item['status']=item.get('graph_status','FAILED')
                if not item.get('graph_status'):
                    item['message']='Graph worker ended without a final result. Inspect Command console.'
                    try:
                        folder=self.resolve(item['path'])
                        (folder/'status.txt').write_text(f'source={item["name"]}\nstatus=FAILED\nelapsed_seconds={item["elapsed"]}\n',encoding='utf-8')
                        with (folder/'run.log').open('a',encoding='utf-8') as log:log.write('\nERROR: '+item['message']+'\n')
                    except OSError as exc:item['message']+=' Could not save failure log: '+str(exc)
            if item["status"] == "STOPPED" and item["action"] in {"schedule", "continue"}:
                item["message"] = "Schedule stopped. No further tasks will launch."
            for task in item["tasks"].values():
                if task.get("status") in {"RUNNING", "PENDING", "CANCELLING"}:
                    task["status"] = "UNKNOWN"
                    task["message"] = "No final task status was received; check the console."
            try:
                self.save_run_name(item)
                self.save(item)
            except OSError as exc:
                item["message"] = "Run ended, but history could not be saved: " + str(exc)
            finally:
                self.processes.pop(identifier, None)
        if process.stdin is not None:
            process.stdin.close()

    def stop(self, identifier):
        if self.launches.cancel(identifier): return {'ok': True}
        with self.lock:
            item = self.commands.get(identifier)
            process = self.processes.get(identifier)
            if not item or not process or item["action"] not in {"watch", "schedule", "continue", "run", "stream", "task-graph"} or item["status"] not in ACTIVE:
                raise ValueError("Choose an active run, watcher or schedule to stop.")
            if item["status"] == "STOPPING":
                return {"ok": True}
            Path(item["control_file"]).write_text("stop", encoding="utf-8")
            item["status"] = "STOPPING"
            if item["action"] in {"schedule", "continue", "task-graph"}:
                item["message"] = "Stopping this "+('graph' if item['action']=='task-graph' else 'schedule')+": no new tasks; cancelling its active files…"
            elif item["action"] in {"run", "stream"}:
                item["message"] = "Stopping this run…"
            if item["action"] != "watch":
                for task in item["tasks"].values():
                    if task.get("status") == "RUNNING":
                        task["status"] = "CANCELLING"
                        task["message"] = "Stopping…"
            self.save(item)
            return {"ok": True}

    def cancel_file(self, identifier, key):
        if key == '_preparing' and self.launches.cancel(identifier): return {'ok': True}
        with self.lock:
            item = self.commands.get(identifier)
            task = item.get("tasks", {}).get(key) if item else None
            if identifier not in self.processes or not task or task.get("status") not in {"RUNNING", "CANCELLING"}:
                raise ValueError("This file is no longer running.")
            if item.get("can_cancel_file") is False:
                raise ValueError("This historical run does not support per-file cancellation.")
            if not task.get("path"):
                raise ValueError("The file is still starting. Try again in a moment.")
            run_dir = self.resolve(task["path"])
            if not run_dir.is_dir():
                raise ValueError("The run folder is not available yet.")
            (run_dir / "_cancel.request").write_text("Requested by user", encoding="utf-8")
            task["status"] = "CANCELLING"
            task["message"] = "Stopping this nested graph and its active tasks…" if task.get('kind')=='graph' else "Stopping this file's automation process…"
            self.save(item)
            return {"ok": True}

    def cached_listing(self, name, loader, ttl):
        # One scan per listing, even if Refresh is clicked during a slow network scan.
        with self.cache_lock:
            cached = self.list_cache.get(name)
            generation = self.cache_generation
            if (not cached or time.monotonic() - cached[0] >= ttl) and name not in self.cache_loading:
                self.cache_loading.add(name)
                def update():
                    try:
                        value = loader()
                        with self.cache_lock:
                            stamp = time.monotonic() if generation == self.cache_generation else 0
                            self.list_cache[name] = (stamp, value)
                            self.cache_errors.pop(name, None)
                    except Exception as exc:
                        with self.cache_lock:
                            self.cache_errors[name] = str(exc)
                            if cached: self.list_cache[name] = (time.monotonic(), cached[1])
                    finally:
                        with self.cache_lock:
                            self.cache_loading.discard(name)
                threading.Thread(target=update, daemon=True).start()
            return cached[1] if cached else []

    def invalidate_lists(self):
        with self.cache_lock:
            self.cache_generation += 1
            self.list_cache = {key: (0, value) for key, (_, value) in self.list_cache.items()}

    def inventory(self):
        paths = set()
        roots = {self.root, *(Path(value) for value in self.folders().values())}
        for root in sorted(roots):
            for base, dirs, names in os.walk(root):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in {"runner", "runs", "tasks", "settings", "__pycache__", "_codebase_backups", "node_modules", "release", "ui", "tests"} and not any((Path(base)/d).resolve().is_relative_to(folder) for folder in (self.tasks,self.settings)))
                for name in sorted(names):
                    path = Path(base) / name
                    if path.suffix.lower() in {".sas", ".egp", ".xlsx", ".txt", ".csv"} and path.resolve().is_relative_to(root.resolve()):
                        paths.add(self.relative(path) or str(path.resolve()))
                    if len(paths) >= 3000:
                        return sorted(paths)
        return sorted(paths)

    @staticmethod
    def display_name(value):
        if not isinstance(value, str) or len(value) > 120 or any(ord(c) < 32 for c in value):
            raise ValueError("Use a run name of up to 120 characters without control characters.")
        return value.strip()

    def save_run_name(self, item):
        if not item.get("display_name"): return
        paths = [item.get("path")] if item["action"] in {"schedule", "continue", "stream", "task-graph"} else [t.get("path") for t in item.get("tasks", {}).values()] if item["action"] == "run" else []
        for value in paths:
            folder = self.run_folder(value)
            if folder and folder.is_dir():
                atomic_json(folder / "run-display.json", {"name": item["display_name"]})

    def rename_run(self, data):
        name = self.display_name(data.get("name", ""))
        with self.lock:
            if data.get('command'):
                item = self.commands.get(data['command'])
                if not item: raise ValueError('Command not found.')
                item['display_name']=name; item['name']=name or item.get('default_name') or item['action']
                self.save(item); self.save_run_name(item)
            else:
                path = self.resolve(data.get('path',''))
                run = self.run_folder(data.get('path'))
                if not run or not path.is_dir(): raise ValueError('Choose a saved task folder.')
                if self.exports.protects(run): raise ValueError('Wait for this task’s ZIP to finish before renaming it.')
                atomic_json(path/'run-display.json', {'name':name})
                for item in self.commands.values():
                    if self.history_key(item.get('path'))==self.history_key(self.relative(path)):
                        item['display_name']=name;item['name']=name or item.get('default_name',path.name)
                    for task in item.get('tasks',{}).values():
                        if self.history_key(task.get('path'))==self.history_key(self.relative(path)):
                            task['display_name']=name
                            if item.get('action')=='run':
                                item['display_name']=name;item['name']=name or item.get('default_name',path.name)
                    self.save(item)
        self.invalidate_lists()
        return {'name':name}

    def artifact_folder(self, value):
        try: folder=self.resolve(value)
        except ValueError: return None
        return folder if folder.parent==self.storage/'artifacts' and folder.name in self.commands and folder.is_dir() else None

    def extracted_project(self, value):
        """Only successful, registered extraction outputs can be exported/opened as projects."""
        key = self.history_key(value)
        if key is None: return None
        with self.lock:
            found = any(c.get("action") == "egp-extract" and c.get("status") == "SUCCESS" and c.get("egp_result") and self.history_key(c.get("path")) == key for c in self.commands.values())
        if not found: return None
        folder = self.resolve(value)
        return folder if folder.is_dir() and folder != self.root else None

    def open_folder(self, data):
        if data.get("command"):
            item = self.commands.get(data["command"], {})
            root = Path(item.get("code_root") or self.root).resolve()
            value = item.get("bundle_result", {}).get("backup")
            if not value: raise ValueError("No backup folder is available.")
            folder = within(root / "_codebase_backups", value)
        else:
            folder = self.resolve(data.get("path", ""))
            if not self.run_folder(self.relative(folder)) and not self.extracted_project(self.relative(folder)) and not self.artifact_folder(self.relative(folder)):
                raise ValueError("Choose a saved run folder.")
        if not folder.is_dir(): raise ValueError("Folder no longer exists.")
        if os.name != "nt": raise ValueError("Opening folders is available in the Windows app.")
        os.startfile(str(folder))
        return {"ok": True}

    def history_key(self, value):
        """Match native and portable saved paths without accepting paths outside the workspace."""
        if not isinstance(value, str) or not value: return None
        try:
            return os.path.normcase(self.relative(self.resolve(value)))
        except (ValueError, OSError):
            return None

    def history(self, limit=500):
        records = []
        for path, kind in self.run_directories():
            row = {"path": self.relative(path), "name": path.name, "kind": kind,
                   "status": "UNKNOWN", "elapsed": None, "started": path.stat().st_mtime}
            if (path/'task-graph-plan.json').is_file():row['kind']='graph'
            status = path / "status.txt"
            if status.is_file():
                values = dict(line.split("=", 1) for line in read_text(status).splitlines() if "=" in line)
                row.update(name=values.get("source", path.name), status=values.get("status", "UNKNOWN"))
                try:
                    row["elapsed"] = float(values["elapsed_seconds"])
                    row["started"] = datetime.fromisoformat(values["started"]).timestamp()
                except (KeyError, ValueError):
                    pass
            summary = path / "run_summary.csv"
            if summary.is_file():
                tasks = list(csv.DictReader(io.StringIO(read_text(summary))))
                row["tasks"] = len(tasks)
                if row["status"] == "UNKNOWN": row["status"] = "SUCCESS" if all(t["status"] in {"SUCCESS", "SKIPPED_SUCCESS", "SKIPPED_PREVIOUS", "ALWAYS_RUN_DEFINITION"} for t in tasks) else "FAILED"
            row["updated"] = max([path.stat().st_mtime] + [p.stat().st_mtime for p in (status, summary) if p.is_file()])
            row["finished"] = row["updated"] if row["status"] not in ACTIVE | {"UNKNOWN"} else None
            row["original_name"] = row["name"]
            row["name"] = read_json(path / "run-display.json", {}).get("name") or row["name"]
            records.append(row)
        return sorted(records, key=lambda x: x["updated"], reverse=True)[:limit]

    def state(self, refresh=False):
        if refresh:
            self.invalidate_lists()
        with self.lock:
            ordered = sorted(self.commands.values(), key=lambda x: (x.get("status") in ACTIVE,x["started"]), reverse=True)
            visible_count = max(200, sum(c.get('status') in ACTIVE for c in ordered))
            commands = json.loads(json.dumps(ordered[:visible_count]))
        for command in commands:
            if command.get("server"): command["server"].pop("query", None)
        history = [dict(row) for row in self.cached_listing("history", self.history, 15)]
        paths = {self.history_key(h["path"]): h for h in history}
        for command in reversed(commands):
            key = self.history_key(command.get("path"))
            if key in paths:
                paths[key].update(status=command["status"], elapsed=command.get("elapsed"), elapsed_base=command.get("elapsed_base", 0), active_started=command["started"], finished=command.get("finished"), updated=command.get("updated") or command.get("finished") or command["started"])
            for task in command.get("tasks", {}).values():
                key = self.history_key(task.get("path"))
                if key in paths:
                    paths[key].update(status=task["status"], elapsed=task.get("elapsed"), active_started=task.get("started"), finished=task.get("finished"), updated=task.get("finished") or task.get("started") or paths[key]["updated"])
        history.sort(key=lambda row: row.get("updated", row["started"]), reverse=True)
        samples = index_samples(self.cached_listing("timings", self.timing_samples, 30))
        for command in commands:
            for task in command.get("tasks", {}).values():
                if task.get("status") in {"RUNNING", "CANCELLING", "PENDING"}:
                    if task.get("kind") not in {"stream","graph"} and not task.get('stream_task'):
                        task["estimate"] = {"seconds": 0, "samples": 0} if task.get("skip") or task.get("status") in {"SKIPPED_SUCCESS", "SKIPPED_PREVIOUS"} else estimate_task(task, samples)
            if command.get("status") in ACTIVE and command.get("action") in {"schedule", "continue"} and command.get("tasks"):
                args = command.get("args", [])
                workers = args[args.index("--workers") + 1] if "--workers" in args else 10
                result = estimate_schedule(list(command["tasks"].values()), workers, samples)
                command["estimate"] = {k: v for k, v in result.items() if k != "tasks"}
        inbox = Path(self.folders()["inbox"])
        queued = self.cached_listing("queue", lambda: sorted(p.name for p in inbox.iterdir() if p.is_file() and p.suffix.casefold() == ".sas" and not p.name.startswith("_")) if inbox.exists() else [], 2)
        return {"version": VERSION, "workspace": str(self.root), "windows": os.name == "nt",
                "openpyxl": importlib.util.find_spec("openpyxl") is not None,
                "files": self.cached_listing("inventory", self.inventory, 30), "commands": commands[:200], "history": history,
                "preferences": self.preferences(), "startup_error": self.startup_error,
                "scan_errors": dict(self.cache_errors), "folders": self.folders(), "awake": self.awake.status(), "shared_work": self.shared_work(),
                "graph_auto_click": self.auto_click is not None,
                "remaining": remaining_work(commands, queued, samples, time.time()),
                "migration": self.migration,
                "data_locations": {"tasks": str(self.tasks), "settings": str(self.settings)},
                "saved_storage": self.cached_listing("storage", lambda: ui_storage.storage_usage(self), 30) or None,
                "initialization_files": self.cached_listing("init", lambda: [str(p) for p in init_files(folder=Path(self.folders()["init"]), extra_folder=inbox)], 5),
                "queued_estimates": {name: estimate_task({"name": name}, samples) for name in queued},
                "server_snapshots": self.server_snapshots(),
                "server_previews": [{"id": c["id"], "status": c["status"], "name": c["name"], "started": c["started"], "library": (c["server"].get("libraries") or [""])[0], **{k:v for k,v in c["server"].items() if k in {"sample", "sample_csv", "connection", "table"}}} for c in commands if c.get("server", {}).get("level") == "preview"],
                "parameters_settings": self.parameter_settings(),
                "projects": self.cached_listing("projects", lambda: ui_projects.listing(self), 3), "queued": queued, "bundle_settings": self.bundle_settings(), "now": time.time()}

    def store_server_catalog(self, item, catalog):
        # Serialize incremental merges so concurrent sibling refreshes cannot overwrite one another.
        with self.catalog_lock:
            config = item["server"]
            with self.lock:
                candidates = sorted((c for c in self.commands.values() if c.get("server", {}).get("snapshot") and c["server"].get("connection") == config["connection"]), key=lambda c:c["server"].get("captured", c.get("finished") or c["started"]), reverse=True)
            previous = self.server_catalog(candidates[0]["id"]) if candidates else self.server_catalog(config["parent_snapshot"]) if config.get("parent_snapshot") else None
            if previous and previous.get("connection") not in {None, config["connection"]}:
                previous = json.loads(json.dumps(previous))
                for row in previous.get("tables", []) + previous.get("column_details", []): row["stale"] = True
            captured = time.time()
            catalog = ui_servers.merge_catalog(previous, catalog, config["level"], config["libraries"], config["table"], captured)
            catalog.update(label=config["label"], template=config["template"], use_init=config["use_init"], connection=config["connection"])
            snapshot = self.storage / "artifacts" / item["id"] / "server-catalog.json"
            atomic_json(snapshot, catalog)
            config.update(snapshot=self.relative(snapshot), captured=captured)
            return catalog

    def server_snapshots(self):
        with self.lock:
            return [{"id": c["id"], "status": c["status"], "started": c["started"],
                     "message": c.get("message", ""), **c["server"]}
                    for c in sorted(self.commands.values(), key=lambda c: c["started"], reverse=True)
                    if c.get("server") and c["server"].get("level") != "preview"]

    def server_catalog(self, identifier):
        with self.lock:
            command = self.commands.get(identifier, {})
            snapshot = command.get("server", {}).get("snapshot")
        if not snapshot:
            raise ValueError("This refresh has no saved snapshot. Inspect its console for details.")
        path = within(self.storage / "artifacts", self.resolve(snapshot))
        stamp = path.stat()
        key = (str(path), stamp.st_mtime_ns, stamp.st_size)
        with self.cache_lock:
            if key in self.catalog_cache: return self.catalog_cache[key]
        result = read_json(path)
        if not isinstance(result, dict): raise ValueError("Saved snapshot is missing or unreadable.")
        with self.cache_lock: self.catalog_cache = {key: result}
        return result

    def timing_samples(self):
        with self.lock:
            commands = json.loads(json.dumps(list(self.commands.values())))
        return duration_history(self.root, commands, self.run_bases(), self.resolve)

    def estimate(self, data):
        samples = index_samples(self.timing_samples())
        if data.get("action") == "schedule":
            from pysas import load_schedule
            workbook = self.input_path(data.get("workbook", ""))
            if not workbook.is_file():
                raise ValueError("Select a schedule workbook first.")
            return estimate_schedule(load_schedule(workbook), int(data.get("workers") or 10), samples)
        return estimate_task({"name": data.get("program", "")}, samples)

    def backup(self, stream=None, length=0, configs_only=False):
        # Hold the launch lock so a command cannot start halfway through a snapshot.
        with self.lock:
            if self.storage_busy:
                raise ValueError("Wait for the current saved-data operation to finish.")
            if self.uploading or self.processes or any(c.get("status") in ACTIVE for c in self.commands.values()):
                raise ValueError("Finish active commands and stop the watcher before transferring saved data.")
            return restore_backup(self, stream, length) if stream is not None else export_backup(self, configs_only)

    def cleanup(self, data):
        with self.lock:
            if self.storage_busy or self.uploading: raise ValueError("Wait for the current saved-data operation to finish.")
            if data.get("token"):
                plan = self.cleanup_plans.pop(data["token"], None)
                if not plan: raise ValueError("Review cleanup before confirming deletion.")
                return ui_storage.delete_runs(self, plan)
            plan = ui_storage.cleanup_plan(self, data.get("mode"))
            token = uuid.uuid4().hex
            self.cleanup_plans = {token: plan}
            return {**plan, "token": token}

    def describe_files(self, path, tasks=(), context_id=None):
        files = []
        task_folders = {}
        for task in tasks:
            if task.get('path'):
                try: task_folders[self.resolve(task['path'])] = (str(task.get('task_id') or task.get('key')),task.get('task_label'))
                except ValueError: pass
        task_folders = dict(sorted(task_folders.items(),key=lambda item:len(item[0].parts),reverse=True))
        from ui_data import safe_files
        candidates = sorted(safe_files(path), key=lambda file: (file.relative_to(path).parts[0] == 'attempts', str(file)))
        for file in candidates[:1000]:
            name = str(file.relative_to(path))
            parts = file.relative_to(path).parts
            task_id,task_label = next((identifier for folder,identifier in task_folders.items() if file.is_relative_to(folder)), (None,None))
            if not task_id and 'tasks' in parts[:-2]: task_id = parts[parts.index('tasks')+1]
            is_log = file.suffix.lower() == '.log' or file.name == 'console.txt'
            label = ((task_label or task_id or context_id)+' · ' if task_id or context_id else '')+file.name
            if 'attempts' in parts: label += ' · earlier attempt'
            files.append(dict(path=self.relative(file), name=name, size=file.stat().st_size,
                              is_log=is_log, inside_task=bool(task_id), task_id=task_id,
                              log_label=label, severity=self.logs.status(file) if file.suffix.lower()=='.log' else 'unknown',
                              internal=file.name in {'.schedule.lock','run-display.json','_cancel.request'} or parts==('launch','request.json')))
        return files, len(candidates)>1000

    def command_details(self, identifier):
        with self.lock:
            command = json.loads(json.dumps(self.commands.get(identifier)))
        if not command: raise ValueError('Command not found.')
        path = command.get('path')
        if not path and command.get('action') == 'run':
            path = next((t.get('path') for t in command.get('tasks',{}).values() if t.get('path')), None)
        if path and self.resolve(path).is_dir():
            detail = self.details(path)
        else:
            artifact = self.storage/'artifacts'/identifier
            files, limited = self.describe_files(artifact) if artifact.is_dir() else ([], False)
            detail = dict(files=files, tasks=[dict(t, task_id=t.get('key'), program=t.get('name')) for t in command.get('tasks',{}).values()],
                          listing_limited=limited, whole_run=False, export_scope=None, export_path='', folder_path='')
        console = self.storage/(identifier+'.txt')
        if console.is_file() and not any(f['path']==self.relative(console) for f in detail['files']):
            detail['files'].insert(0,dict(path=self.relative(console),name='Command console',is_log=True,log_label='Command console',severity='error' if command['status'] in {'FAILED','SAS_ERROR','CONNECTION_LOST'} else 'unknown'))
        detail['can_rename']=True
        if command.get('action','').startswith('bundle-'): detail['project_id']=ui_projects.key(command.get('code_root') or str(self.root))
        if not detail.get('folder_path') and (self.storage/'artifacts'/identifier).is_dir():
            detail.update(folder_path=self.relative(self.storage/'artifacts'/identifier), export_scope='command', export_path=self.relative(self.storage/'artifacts'/identifier))
        detail.update(command_id=command['id'], command=self.inspector_command(command), name=command['name'], status=command['status'], description=('Graph run · '+str(command.get('workers',10))+' parallel tasks') if command['action']=='task-graph' else 'py pysas.py '+' '.join(command.get('args',[])))
        return detail

    @staticmethod
    def inspector_command(command):
        return {key: command[key] for key in ('id','action','name','status','started','finished','elapsed','elapsed_base','parts') if key in command} if command else None

    def details(self, relative):
        path = self.resolve(relative)
        if not path.is_dir() or not relative: raise ValueError("Choose a run folder.")
        summary = path/'run_summary.csv'
        tasks = list(csv.DictReader(io.StringIO(read_text(summary)))) if summary.is_file() else []
        graph_plan=read_json(path/'task-graph-plan.json',{})
        graph_definitions={t['task_id']:t for t in graph_plan.get('tasks',[]) if isinstance(t,dict) and t.get('task_id')}
        if graph_definitions and not tasks:
            tasks=[dict(t,status='PENDING',elapsed=None) for t in graph_definitions.values() if t.get('parent_id')==graph_plan.get('root_parent')]
        from pysas import safe_name
        for task in tasks:
            # Derive task folders from this schedule, including restored/moved runs.
            definition=graph_definitions.get(task['task_id'],{})
            candidate = path/definition['path'] if definition.get('path') else path/'tasks'/safe_name(task['task_id'])
            if definition:task.update({key:definition[key] for key in ('kind','parent_id','node_path','label_path','depends_on','reused_elapsed') if key in definition})
            if not candidate.resolve().is_relative_to(path):raise ValueError('Task folder is outside this graph run.')
            if candidate.is_dir(): task['path'] = self.relative(candidate)
            try:
                task['elapsed'] = float(task['elapsed']) if task.get('elapsed') is not None and task.get('elapsed')!='' else sum(float(task.get(k) or 0)*factor for k,factor in (('duration_hours',3600),('duration_minutes',60),('duration_seconds',1))) if 'duration_hours' in task else None
            except (ValueError, TypeError): task['elapsed'] = None
            task['key'] = task['task_id']; task['name'] = task.get('program', task['task_id'])
        status, name = 'UNKNOWN', read_json(path/'run-display.json',{}).get('name','') or path.name
        if (path/'status.txt').is_file():
            values = dict(line.split('=',1) for line in read_text(path/'status.txt').splitlines() if '=' in line)
            status = values.get('status','UNKNOWN'); name = read_json(path/'run-display.json',{}).get('name') or values.get('source') or name
        elif tasks:
            status = 'SUCCESS' if all(t.get('status') in {'SUCCESS','SKIPPED_SUCCESS','SKIPPED_PREVIOUS','ALWAYS_RUN_DEFINITION'} for t in tasks) else 'FAILED'
        owner = None
        self_task = None
        with self.lock:
            for command in sorted(self.commands.values(), key=lambda c:c.get('started',0), reverse=True):
                direct = self.history_key(relative) in {self.history_key(command.get('path')),self.history_key(command.get('resume_path'))}
                matched = next((t for t in command.get('tasks',{}).values() if self.history_key(t.get('path'))==self.history_key(relative)), None)
                if direct:
                    owner = command; status = command['status']; name = command.get('display_name') or name
                    if command.get('action') == 'stream' and command.get('tasks', {}).get('stream'):
                        self_task = dict(command['tasks']['stream'])
                    if not tasks: tasks = [dict(t,task_id=t.get('key'),program=t.get('name')) for t in command.get('tasks',{}).values() if self.history_key(t.get('path')) != self.history_key(relative)]
                    for task in tasks:
                        saved = command.get('tasks',{}).get(task['task_id'],{})
                        task.update({field:saved[field] for field in ('section','row_start','row_end','status','elapsed','started','path','depends_on') if field in saved})
                        task['command_id']=command['id']; task['key']=task['task_id']; task['name']=task.get('program',task['task_id'])
                    break
                if matched:
                    owner = command; self_task = dict(matched); status = matched['status']; name = read_json(path/'run-display.json',{}).get('name') or matched.get('display_name') or matched.get('name') or name
                    for task in tasks:
                        saved=command.get('tasks',{}).get(task['task_id'],{})
                        task.update({field:saved[field] for field in ('status','elapsed','started','path','depends_on') if field in saved})
                        task['command_id']=command['id'];task['key']=task['task_id'];task['name']=task.get('program',task['task_id'])
                    break
        file_tasks=tasks
        if graph_definitions:
            file_tasks=[]
            for definition in graph_definitions.values():
                candidate=(path/definition['path']).resolve()
                if candidate.is_relative_to(path):file_tasks.append(dict(definition,path=self.relative(candidate),task_label=' / '.join(definition.get('label_path',[])) or definition['program']))
        files, limited = self.describe_files(path, file_tasks, str(self_task.get("key")) if self_task else None)
        if (path / 'stream-plan.json').is_file(): files = ui_stream.inspector_files(files)
        if owner and (self.storage/(owner['id']+'.txt')).is_file():
            # The global command console belongs to its top-level task, not each child.
            if path == self.run_folder(relative):
                files.append(dict(path=self.relative(self.storage/(owner['id']+'.txt')),name='Command console',is_log=True,log_label='Command console',severity='unknown'))
        run, project = self.run_folder(relative), self.extracted_project(relative)
        if owner and run == path: name = read_json(path/'run-display.json',{}).get('name') or owner['name']
        previous = ''
        if run == path and graph_plan.get('mode') == 'continue':
            prior = (owner or {}).get('graph_snapshot_from') or graph_plan.get('continued_from')
            if self.run_folder(prior) and self.resolve(prior).is_dir(): previous = prior
        return dict(command_id=owner["id"] if owner else None, command=self.inspector_command(owner), self_task=self_task, files=files,tasks=tasks,listing_limited=limited,name=name,status=status,whole_run=run==path,
                    graph_continue=self.relative(path) if run and ui_task_graph.can_continue(path, status) else '',
                    graph_previous=previous,
                    folder_path=self.relative(path) if run or project else '', can_rename=bool(run),
                    export_scope='project' if project else ('run' if run==path else 'task') if run else None,
                    export_path=self.relative(project or path) if project or run else '')

    def copy_file(self, relative=None, command=None, export=None):
        if command:
            item = self.commands.get(command, {})
            if not item.get("download"): raise ValueError("No completed file is available.")
            path = within(self.storage / "artifacts", item["download"])
        elif export:
            job = self.exports.get(export)
            if job["status"] != "READY": raise ValueError("Wait for the ZIP to finish.")
            path = self.resolve(job["path"])
        else:
            path = self.input_path(relative)
        if not path.is_file():
            raise ValueError("Select an existing file to copy.")
        windows_clipboard.copy_file(path)
        return {"name": path.name}

    def preview(self, relative):
        path = self.input_path(relative)
        if path.suffix.lower() == ".xlsx":
            try:
                import openpyxl
            except ImportError:
                raise ValueError("Install openpyxl to preview Excel workbooks; you can still download the file.")
            workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                sheets = []
                for sheet in workbook.worksheets[:10]:
                    rows = []
                    for row in sheet.iter_rows(max_row=101, max_col=min(sheet.max_column or 1, 30), values_only=True):
                        rows.append([str(v) if v is not None else "" for v in row])
                    sheets.append({"name": sheet.title, "rows": rows})
                return {"sheets": sheets, "note": "Preview: up to 100 data rows, 30 columns, and 10 sheets."}
            finally:
                workbook.close()
        if path.suffix.lower() not in TEXT_SUFFIXES:
            raise ValueError("Download this file to open it in its application.")
        return {"text": read_text(path, limit=60000 if path.suffix.lower() == ".log" or path.name == "console.txt" else 400000, tail=path.suffix.lower() == ".log" or path.name == "console.txt"),
                "modified": path.stat().st_mtime, "size": path.stat().st_size}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, value, status=200, content_type="application/json; charset=utf-8"):
        body = json.dumps(value, default=str).encode() if isinstance(value, (dict, list)) else value
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        host = self.headers.get("Host", "")
        expected = "127.0.0.1:" + str(self.server.server_port)
        if host != expected:
            self.respond({"error": "Invalid host."}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin and origin != "http://" + expected:
            self.respond({"error": "Invalid origin."}, 403)
            return False
        return True

    def send_archive(self, result):
        stream, name = result
        with stream:
            size = stream.seek(0, 2)
            stream.seek(0)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name))
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            shutil.copyfileobj(stream, self.wfile, 256 * 1024)

    def do_GET(self):
        if not self.authorized():
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        value = lambda key: query.get(key, [""])[0]
        try:
            if url.path == "/api/state":
                self.respond({**self.server.app.state(refresh=value("refresh") == "1"), "token": self.server.token})
            elif url.path == "/api/data-migration":
                self.respond(self.server.app.migration or {"status":"IDLE"})
            elif url.path == "/api/graphs":
                self.respond(ui_graph.load(self.server.app, value("id")) if value("id") else {"graphs": ui_graph.listing(self.server.app), "sources": ui_graph.sources(self.server.app)})
            elif url.path == "/api/task-graph-manual":
                manual=APP_DIR/"docs"/"graph-json-manual.md"
                self.send_response(200);self.send_header("Content-Type","text/markdown; charset=utf-8");self.send_header("Content-Disposition","attachment; filename=PySAS-Graph-JSON-Manual.md");self.send_header("Content-Length",str(manual.stat().st_size));self.end_headers();self.wfile.write(manual.read_bytes())
            elif url.path == "/api/project-details":
                self.respond(ui_projects.detail(self.server.app, value("id"), value("version") or None))
            elif url.path == "/api/stream-job":
                self.respond(self.server.app.stream_jobs.get(value("id")))
            elif url.path == "/api/export-status":
                self.respond(self.server.app.exports.get(value("id")))
            elif url.path == "/api/run-zip":
                self.send_archive(archive_folder(self.server.app.root, str(self.server.app.resolve(value("path"))), self.server.app.tasks))
            elif url.path == "/api/backup":
                self.send_archive(self.server.app.backup())
            elif url.path == "/api/server-catalog":
                self.respond(self.server.app.server_catalog(value("id")))
            elif url.path == "/api/parameters":
                self.respond(ui_parameters.load_parameters(self.server.app.settings, value("name")))
            elif url.path == "/api/command-details":
                self.respond(self.server.app.command_details(value("id")))
            elif url.path == "/api/details":
                self.respond(self.server.app.details(value("path")))
            elif url.path == "/api/log-summary":
                self.respond(self.server.app.logs.summary(self.server.app.input_path(value("path")), value("kind") or "all", value("offset") or 0, value("issue") if value("issue") else None, value("revision")))
            elif url.path == "/api/preview":
                self.respond(self.server.app.preview(value("path")))
            elif url.path == "/api/console":
                identifier = value("id")
                if identifier not in self.server.app.commands:
                    raise ValueError("Command not found.")
                path = self.server.app.storage / (identifier + ".txt")
                if path.exists():
                    with path.open("rb") as f:
                        f.seek(max(0, path.stat().st_size - 100_000))
                        console = f.read().decode("utf-8", errors="replace")
                else:
                    console = "Waiting for output…"
                with self.server.app.lock:
                    tasks = list(self.server.app.commands[identifier].get("tasks", {}).values())[-8:]
                for task in tasks:
                    if task.get("path"):
                        stage = self.server.app.resolve(task["path"]) / ("execution/console.txt" if task.get("kind") == "stream" else "console.txt")
                        if stage.is_file():
                            console += "\n\n--- " + str(task.get("name", task.get("key", "File"))) + " ---\n" + read_text(stage, limit=8000, tail=True)
                self.respond({"text": console})
            elif url.path == "/api/server-preview":
                item = self.server.app.commands.get(value("id"), {})
                sample = item.get("server", {}).get("sample")
                if not sample: raise ValueError("No completed preview is available.")
                path = within(self.server.app.storage / "artifacts", self.server.app.resolve(sample))
                result = read_json(path)
                if not isinstance(result, dict): raise ValueError("Saved preview is missing or unreadable.")
                self.respond(result)
            elif url.path == "/api/dictionary":
                catalog = self.server.app.server_catalog(value("id"))
                rows = ui_explore.dictionary_rows(catalog, value("libraries"), value("q"))
                offset = min(max(0, int(value("offset") or 0)), max(0, (len(rows)-1)//200*200))
                self.respond({"headers": ui_explore.DICTIONARY_HEADERS, "rows": rows[offset:offset+200], "offset": offset, "total": len(rows), "page_size": 200})
            elif url.path == "/api/metadata-job":
                self.respond(self.server.app.metadata_jobs.get(value("id")))
            elif url.path == "/api/download":
                if value("export"):
                    job = self.server.app.exports.get(value("export"))
                    if job["status"] != "READY": raise ValueError("Wait for the ZIP to finish.")
                    path = self.server.app.resolve(job["path"])
                elif value("command"):
                    item = self.server.app.commands.get(value("command"), {})
                    if not item.get("action", "").startswith("bundle-") or item.get("status") != "SUCCESS" or not item.get("download"):
                        raise ValueError("No completed bundle is available for this command.")
                    path = within(self.server.app.storage / "artifacts", item["download"])
                else:
                    path = self.server.app.input_path(value("path"))
                if not path.is_file():
                    raise ValueError("File not found.")
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(path.name))
                self.send_header("Content-Length", str(path.stat().st_size))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                with path.open("rb") as f:
                    while chunk := f.read(256 * 1024):
                        self.wfile.write(chunk)
            else:
                name = {"/": "index.html", "/app.js": "app.js", "/keyboard.js": "keyboard.js", "/graph.js": "graph.js", "/graph-layout.js":"graph-layout.js", "/stream.js": "stream.js", "/source-cards.js": "source-cards.js", "/graph.css": "graph.css", "/style.css": "style.css", "/icon.svg": "icon.svg"}.get(url.path)
                if not name:
                    self.respond({"error": "Not found."}, 404)
                    return
                path = APP_DIR / "ui" / name
                self.respond(path.read_bytes(), content_type=mimetypes.guess_type(name)[0] or "text/plain")
        except (ValueError, OSError, KeyError) as exc:
            self.respond({"error": str(exc)}, 400)

    def do_POST(self):
        if not self.authorized():
            return
        if not secrets.compare_digest(self.headers.get("X-PySAS-Token", ""), self.server.token):
            self.respond({"error": "Refresh the workbench before trying again."}, 403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            url = urlsplit(self.path)
            if url.path not in {'/api/task-graph-file', '/api/task-graph-history', '/api/task-graph-source', '/api/graph-auto-click'}:
                self.server.app.invalidate_lists()
            if url.path == "/api/parameters/import":
                if not 0 <= length <= ui_parameters.PARAMETER_LIMIT:
                    raise ValueError("Parameter files must be 128 KB or smaller.")
                name = ui_parameters.parameter_name(parse_qs(url.query).get("name", [""])[0])
                self.connection.settimeout(60)
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("Parameter file upload was interrupted.")
                self.respond({"name": name, "text": ui_parameters.parameter_text(raw.decode(text_encoding(raw)))})
                return
            if url.path == "/api/restore":
                self.connection.settimeout(60)
                self.respond(self.server.app.backup(self.rfile, length))
                return
            if url.path == "/api/stream-import":
                if not 0 < length <= ui_stream.JSON_LIMIT: raise ValueError("Run stream JSON must be 128 MB or smaller.")
                self.connection.settimeout(120)
                raw = self.rfile.read(length)
                if len(raw) != length: raise ValueError("Stream JSON upload was interrupted.")
                self.respond({"stream": ui_stream.import_document(self.server.app, raw)})
                return
            if url.path == '/api/task-graph-import':
                if not 0 < length <= ui_stream.JSON_LIMIT: raise ValueError('Graph JSON must be 128 MB or smaller.')
                self.connection.settimeout(120)
                raw = self.rfile.read(length)
                if len(raw) != length: raise ValueError('Graph JSON upload was interrupted.')
                self.respond({'graph': ui_task_graph.import_document(self.server.app, raw)})
                return
            if url.path == "/api/upload":
                if not 0 <= length <= UPLOAD_LIMIT:
                    raise ValueError("Each file must be 512 MB or smaller.")
                self.connection.settimeout(60)
                self.respond(self.server.app.upload(parse_qs(url.query), self.rfile, length))
                return
            limit = 2 * 1024 * 1024 + 4096 if url.path in {"/api/graphs", "/api/graph-validate", "/api/graph-run"} else 1024 * 1024
            if url.path.startswith('/api/stream-') or url.path == '/api/submit': limit = 20 * 1024**2
            if url.path.startswith('/api/task-graph'): limit = ui_task_graph.REQUEST_LIMIT
            if length < 0 or length > limit:
                raise ValueError("Request is too large.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Expected an object.")
            if self.path == '/api/submit':
                self.respond(self.server.app.launches.start(data))
            elif self.path == '/api/rerun':
                self.respond(self.server.app.launches.replay(data))
            elif self.path == "/api/quit":
                self.respond({"message": "Closing PySAS after active jobs finish."})
                threading.Thread(target=self.server.request_close, daemon=True).start()
            elif self.path == "/api/graphs":
                self.respond(ui_graph.save(self.server.app, data))
            elif self.path == '/api/task-graph-refresh':
                self.respond({"graph":ui_task_graph.refresh(self.server.app,data.get("graph"))})
            elif self.path == '/api/task-graph-history':
                self.respond(ui_task_graph.card_history(self.server.app, data))
            elif self.path == '/api/task-graph-file':
                definition = ui_task_graph.file_definition(data.get('graph'))
                self.respond((json.dumps(definition, ensure_ascii=False, indent=2)+'\n').encode('utf-8'))
            elif self.path == '/api/task-graph-source':
                self.respond(ui_task_graph.read_sas(self.server.app, data.get('path'), data.get('name', ''), link=data.get('link') is True))
            elif self.path == '/api/task-graph-browse':
                if os.name != 'nt': raise ValueError('Enter the local source path to link a file on this computer.')
                from windows_app import browse_source
                app = self.server.app
                suffix = data.get('suffix')
                if suffix not in ('.sas', '.egp'): raise ValueError('Choose a SAS or EGP source.')
                path = browse_source(suffix, app.folders()['inputs'])
                if path and Path(path).suffix.lower() != suffix: raise ValueError('Choose a '+suffix+' file.')
                file = None
                if path:
                    file = (ui_task_graph.read_sas(app, path, link=True) if suffix == '.sas'
                            else dict(ui_stream.describe(app, path), origin_path=str(app.input_path(path))))
                self.respond({'file': file})
            elif self.path == '/api/task-graph-check':
                graph = ui_task_graph.validate(data.get('graph'))
                levels=list(ui_task_graph.levels(graph))
                self.respond({'nodes':sum(len(level['nodes']) for _,level in levels),'setup':sum(len(level['setup']) for _,level in levels),'edges':sum(len(level['edges']) for _,level in levels),'graphs':len(levels)})
            elif self.path == "/api/graph-source":
                self.respond(ui_graph.link_file(self.server.app, data))
            elif self.path == "/api/graph-egp":
                self.respond(ui_graph.egp_programs(self.server.app, data))
            elif self.path == "/api/graph-validate":
                graph = ui_graph.bind(self.server.app, data.get("graph"), runnable=True)
                self.respond({"nodes": len(graph["nodes"]), "setup": len(graph["setup"]), "workers": graph["workers"]})
            elif self.path == "/api/graph-run":
                self.respond(ui_graph.launch(self.server.app, data))
            elif self.path == "/api/stream-file":
                self.respond(ui_stream.describe(self.server.app, data.get("path", ""), ui_stream.label(data.get("name", ""), limit=200) or None))
            elif self.path == '/api/stream-refresh':
                self.respond({'stream': ui_stream.refresh_document(self.server.app, data.get('stream')), 'checked_at': time.time()})
            elif self.path == "/api/stream-job":
                self.respond(self.server.app.stream_jobs.start(data))
            elif self.path == "/api/stream-analyze":
                code = data.get('code')
                if not isinstance(code, str) or len(code.encode('utf-8')) > ui_stream.INLINE_LIMIT: raise ValueError('Inline code must be 1 MB or smaller.')
                self.respond(ui_stream.scan_source(code))
            elif self.path in {"/api/stream-source", "/api/stream-export"}:
                self.respond(ui_stream.artifact(self.server.app, data.get("stream"), "source" if self.path.endswith("source") else "json"))
            elif self.path == "/api/stream-estimate":
                self.respond(ui_stream.estimate(self.server.app, data.get("stream")))
            elif self.path == "/api/stream-run":
                self.respond(self.server.app.launch(dict(action="stream", stream=data.get("stream"))))
            elif self.path == "/api/export":
                self.respond(self.server.app.exports.start(data.get("scope"), data.get("path", "")))
            elif self.path == "/api/cleanup":
                self.respond(self.server.app.cleanup(data))
            elif self.path == "/api/copy-file":
                self.respond(self.server.app.copy_file(data.get("path", ""), data.get("command"), data.get("export")))
            elif self.path == "/api/parameters/select":
                self.respond(self.server.app.select_parameters(data.get("name")))
            elif self.path == "/api/parameters/save":
                self.respond(self.server.app.save_parameters(data))
            elif self.path == "/api/run-plan":
                self.respond(self.server.app.run_plan(data))
            elif self.path == "/api/metadata-job":
                self.respond(self.server.app.metadata_jobs.start(data))
            elif self.path == "/api/metadata-job/stop":
                self.respond(self.server.app.metadata_jobs.stop(data.get("id")))
            elif self.path == "/api/run-name":
                self.respond(self.server.app.rename_run(data))
            elif self.path == "/api/open-folder":
                self.respond(self.server.app.open_folder(data))
            elif self.path == "/api/import-legacy-runs":
                self.respond(ui_paths.start_legacy_import(self.server.app))
            elif self.path == "/api/data-locations":
                self.respond(self.server.app.update_data_locations(data))
            elif self.path == "/api/preferences":
                self.respond(self.server.app.update_preferences(data))
            elif self.path == "/api/shared-work":
                self.respond(self.server.app.update_shared_work(data))
            elif self.path == "/api/estimate":
                self.respond(self.server.app.estimate(data))
            elif self.path == "/api/launch":
                self.respond(self.server.app.launch(data))
            elif self.path == "/api/folders":
                self.respond(self.server.app.update_folders(data))
            elif self.path == "/api/awake":
                self.respond(self.server.app.awake.set(data.get("enabled")))
            elif self.path == "/api/graph-auto-click":
                app = self.server.app
                if app.auto_click is None or getattr(app, 'closing', False):
                    raise ValueError('Open the PySAS Windows app to use auto-click.')
                if 'ticket' not in data:
                    self.respond({'ticket': app.auto_click.prepare()})
                else:
                    clicked = app.auto_click.click(data['ticket'])
                    result = {'clicked': clicked}
                    if clicked:
                        try:
                            app.awake.pulse()
                        except (ValueError, OSError) as exc:
                            result['power_error'] = str(exc)
                    self.respond(result)
            elif self.path == '/api/project-name':
                self.respond(ui_projects.rename(self.server.app, data))
                self.server.app.invalidate_lists()
            elif self.path == '/api/project-update':
                self.respond(ui_projects.update(self.server.app, data.get('id')))
            elif self.path == '/api/project-copy':
                self.respond(ui_projects.copy_latest(self.server.app, data.get('id')))
            elif self.path == "/api/bundle-paths":
                self.respond(self.server.app.update_bundle_paths(data))
            elif self.path == "/api/cancel-file":
                self.respond(self.server.app.cancel_file(data.get("id"), data.get("key")))
            elif self.path == "/api/stop":
                self.respond(self.server.app.stop(data.get("id")))
            else:
                self.respond({"error": "Not found."}, 404)
        except (ValueError, TypeError, OSError, zipfile.BadZipFile) as exc:
            self.respond({"error": str(exc)}, 400)


class LocalServer(ThreadingHTTPServer):
    def request_close(self):
        with self.app.lock:
            if getattr(self.app, "closing", False):
                return
            self.app.closing = True
            watchers = [key for key, item in self.app.commands.items() if item['action']=='watch' and (key in self.app.processes or item.get('preparing'))]
        for key in watchers:
            try:
                self.app.stop(key)
            except (OSError, ValueError):
                pass
        while self.app.processes or getattr(self.app, "storage_busy", False) or self.app.metadata_jobs.working() or self.app.stream_jobs.working() or (getattr(self.app,'launches',None) and self.app.launches.working()):
            time.sleep(.2)
        self.shutdown()

    def server_bind(self):
        # Avoid reverse DNS lookups: this service is explicitly loopback-only.
        socketserver.TCPServer.server_bind(self)
        self.server_name = "127.0.0.1"
        self.server_port = self.server_address[1]

    def server_close(self):
        super().server_close()
        if hasattr(self, "app"):
            self.app.awake.close()
            self.app.stream_jobs.close()
            self.app.launches.close()
        for data_lock in getattr(self, "data_locks", []): data_lock.close()
        self.data_locks = []
        handle = getattr(self, "workspace_lock", None)
        if handle is not None:
            handle.close()
            self.workspace_lock = None


def make_server(workspace, port=0):
    storage = workspace.resolve() / ".pysas-ui"
    storage.mkdir(exist_ok=True)
    handle = (storage / "server.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if handle.seek(0, 2) == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise ValueError("A workbench is already running for this workspace. Use its browser window or stop its launcher first.")
    data_locks = []
    try:
        for folder in sorted(ui_paths.locations(workspace.resolve()).values()):
            data_locks.append(ui_paths.lock_folder(folder))
        app = Workbench(workspace)
        server = LocalServer(("127.0.0.1", port), Handler)
    except Exception:
        handle.close()
        for data_lock in data_locks: data_lock.close()
        raise
    server.data_locks = data_locks
    server.workspace_lock = handle
    server.app = app
    server.token = secrets.token_urlsafe(32)
    return server


def main():
    parser = argparse.ArgumentParser(description="Start the local PySAS workbench")
    parser.add_argument("--workspace", type=Path, default=APP_DIR)
    parser.add_argument("--port", type=int, default=0)
    window_options = parser.add_mutually_exclusive_group()
    window_options.add_argument("--no-browser", action="store_true", help="start the server without opening a window")
    window_options.add_argument("--browser", action="store_true", help="open a normal browser tab instead of the Windows app window")
    parser.add_argument("--ready-file", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.stdout is None or sys.stderr is None:
        storage = args.workspace.resolve() / ".pysas-ui"
        storage.mkdir(parents=True, exist_ok=True)
        output = (storage / "launcher.log").open("a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = output
    server = make_server(args.workspace, args.port)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"PySAS Workbench {VERSION}\nWorkspace: {args.workspace.resolve()}\n{url}", flush=True)
    monitor_stop = threading.Event()
    window_process = None
    def ready():
        if args.ready_file:
            temp = args.ready_file.with_suffix(".tmp")
            temp.write_text(url, encoding="utf-8")
            temp.replace(args.ready_file)
    def watch_window(process):
        from windows_app import process_windows, brand_window
        opened = False
        deadline = time.monotonic() + 45
        missing_since = None
        branded = {}
        while not monitor_stop.wait(.5):
            windows = process_windows(process.pid)
            if windows:
                missing_since = None
                for hwnd in windows:
                    count, last = branded.get(hwnd, (0, 0))
                    if count >= 3 or time.monotonic() - last < 3:
                        continue
                    try:
                        brand_window(hwnd, args.workspace, APP_DIR / "ui" / "icon.ico")
                        branded[hwnd] = (count + 1, time.monotonic())
                    except OSError as exc:
                        print(f"Taskbar identity: {exc}", flush=True)
                if not opened:
                    opened = True
                    ready()
            elif opened:
                missing_since = missing_since or time.monotonic()
                if time.monotonic() - missing_since > 2:
                    server.request_close()
                    return
            elif time.monotonic() > deadline or process.poll() is not None:
                print("The app window could not be opened. Use START_PYSAS_BROWSER.bat or inspect launcher.log.", flush=True)
                server.request_close()
                return
    try:
        if not args.no_browser:
            if os.name == "nt" and not args.browser:
                window_process = launch_app_window(url, server.app.storage / "app-profile")
                if window_process is None:
                    raise RuntimeError("Install Microsoft Edge or Google Chrome, or use START_PYSAS_BROWSER.bat.")
                from windows_app import AutoClick
                server.app.auto_click = AutoClick(window_process)
                threading.Thread(target=watch_window, args=(window_process,), daemon=True).start()
            else:
                if not webbrowser.open(url):
                    raise RuntimeError("Could not open the browser. Use START_PYSAS_CONSOLE.bat --no-browser.")
                ready()
        else:
            ready()
        threading.Thread(target=server.app.start_saved_watcher, daemon=True).start()
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        # shutdown() must run outside the serve_forever thread.
        threading.Thread(target=server.request_close, daemon=True).start()
        while server.app.processes:
            time.sleep(.2)
    finally:
        monitor_stop.set()
        if window_process is not None:
            from windows_app import close_windows
            close_windows(window_process.pid)
            try:
                window_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                print("Browser is still finishing shutdown.", flush=True)
        server.server_close()


if __name__ == "__main__":
    main()
