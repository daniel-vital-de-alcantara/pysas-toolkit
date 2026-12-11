"""Stream-task graph definitions, portable import and frozen run preparation."""
from __future__ import annotations

import hashlib
import csv
import io
import json
import math
from pathlib import Path
import re
import uuid
from datetime import datetime
import shutil
import time

import egp_extract
import ui_stream

FORMAT = 'pysas-task-graph-2'
FILE_FORMAT = 'pysas-task-graph-3'
AUTHORING_FORMAT = 'pysas-task-graph-authoring-2'
FORMATS = {FILE_FORMAT, FORMAT, 'pysas-task-graph-1'}
AUTHORING_FORMATS = {AUTHORING_FORMAT, 'pysas-task-graph-authoring-1'}
REQUEST_LIMIT = 20 * 1024**2
MAX_DEPTH = 8
MAX_CARDS = 1000
ACTIVE_TASK_STATES = {'PENDING', 'RUNNING', 'CANCELLING'}


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', value):
        raise ValueError('Graph and task IDs must be unique letters, digits, underscores or hyphens.')
    return value


def number(value, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError('Invalid canvas position or zoom.')
    return value


def validate(value, *, require_checksums=False, _depth=0, _budget=None):
    if _depth > MAX_DEPTH: raise ValueError('Graphs can be nested up to 8 levels deep.')
    if _budget is None: _budget = dict(cards=0, rows=0, inline=0, edges=0)
    if not isinstance(value, dict) or value.get('format') not in FORMATS:
        raise ValueError('Choose a PySAS task graph JSON.')
    # Each task uses the same source/selection schema as Run stream.
    defaults = ui_stream.validate(dict(value, format=ui_stream.FORMAT, rows=[]), allow_paths=not require_checksums)
    workers = value.get('workers', 10)
    if type(workers) is not int or not 1 <= workers <= 32: raise ValueError('Choose 1 to 32 parallel tasks.')
    view = value.get('viewport', {})
    if not isinstance(view, dict): raise ValueError('Invalid graph viewport.')
    result = dict(format=FORMAT, id=identifier(value.get('id')), name=defaults['name'], workers=workers,
                  egp=defaults['egp'], connection_mode=defaults['connection_mode'], server_program=defaults['server_program'],
                  shared_work=defaults['shared_work'], viewport=dict(x=number(view.get('x', 50), -100000, 100000),
                  y=number(view.get('y', 210), -100000, 100000), zoom=number(view.get('zoom', 1), .25, 2)),
                  setup=[], nodes=[], edges=[])
    for key in ('inherit_connection', 'inherit_shared_work'):
        if key in value or _depth:
            setting = value.get(key, True)
            if type(setting) is not bool: raise ValueError(key + ' must be a checkbox value.')
            result[key] = setting
    ids, source_ids, total_rows, total_inline = set(), set(), 0, 0
    for key, limit in (('setup', 100), ('nodes', 200)):
        items = value.get(key, [])
        if not isinstance(items, list) or len(items) > limit: raise ValueError(f'Use at most {limit} {key} cards.')
        for node in items:
            if not isinstance(node, dict): raise ValueError('Invalid task card.')
            key_id = identifier(node.get('id'))
            if key_id.casefold() in ids: raise ValueError('Task IDs must be unique across tasks and shared setup.')
            ids.add(key_id.casefold())
            _budget['cards'] += 1
            if _budget['cards'] > MAX_CARDS: raise ValueError('Use at most 1,000 cards across the graph and all nested graphs.')
            kind = node.get('kind', 'task')
            if kind not in {'task', 'graph'}: raise ValueError('Choose a task card or a graph card.')
            if kind == 'graph':
                if key == 'setup': raise ValueError('Shared setup must contain source cards, not graphs.')
                if node.get('rows'): raise ValueError('Graph cards contain a graph, not source rows.')
                child = validate(node.get('graph'), require_checksums=require_checksums, _depth=_depth+1, _budget=_budget)
                result[key].append(dict(id=key_id, name=ui_stream.label(node.get('name', ''), 'Untitled graph'), kind='graph', rows=[],
                    x=number(node.get('x', 0), -100000, 100000), y=number(node.get('y', 0), -100000, 100000), graph=child))
                continue
            if node.get('graph') is not None: raise ValueError('Use a graph card to contain a nested graph.')
            stream = ui_stream.validate(dict(node, format=ui_stream.FORMAT, egp=None, shared_work={}), allow_paths=not require_checksums)
            for row in stream['rows']:
                original = next(r for r in node['rows'] if r['id'] == row['id'])
                if original.get('legacy_source'):
                    legacy = original['legacy_source']
                    if not isinstance(legacy, str) or len(legacy) > 4096: raise ValueError('Invalid previous source path.')
                    row['legacy_source'] = legacy
                units = row['programs'] if row['source_kind'] == 'egp' else [row]
                total_rows += len(units)
                if row['source_kind'] == 'inline': total_inline += len(row['code'].encode('utf-8'))
                for unit in [row, *row['programs']]:
                    if unit['id'] in source_ids: raise ValueError('Source card and program IDs must be unique across the graph.')
                    source_ids.add(unit['id'])
            result[key].append(dict(id=key_id, name=stream['name'], rows=stream['rows'],
                x=number(node.get('x', 0), -100000, 100000), y=number(node.get('y', 0), -100000, 100000),
                export_html=stream['export_html'], export_tables=stream['export_tables'], consolidate_tables=stream['consolidate_tables']))
    if total_rows > 1000 or total_inline > ui_stream.SOURCE_LIMIT: raise ValueError('A graph supports 1,000 source programs and 16 MB of inline code in total.')
    _budget['rows'] += total_rows; _budget['inline'] += total_inline
    if _budget['rows'] > 1000 or _budget['inline'] > ui_stream.SOURCE_LIMIT:
        raise ValueError('Nested graphs together support 1,000 source programs and 16 MB of inline code in total.')
    edges = value.get('edges', [])
    if not isinstance(edges, list) or len(edges) > 2000: raise ValueError('Use at most 2,000 dependencies.')
    tasks, pairs = {n['id'] for n in result['nodes']}, set()
    for edge in edges:
        if not isinstance(edge, dict) or edge.get('from') not in tasks or edge.get('to') not in tasks or edge['from'] == edge['to']:
            raise ValueError('Dependencies must connect different task cards. Shared setup applies to every task without arrows.')
        pair = (edge['from'], edge['to'])
        if pair in pairs: raise ValueError('This dependency already exists.')
        pairs.add(pair); result['edges'].append(dict(zip(('from', 'to'), pair)))
    _budget['edges'] += len(edges)
    if _budget['edges'] > 5000: raise ValueError('Use at most 5,000 dependencies across all graph levels.')
    remaining = set(tasks)
    while remaining:
        ready = {task for task in remaining if not any(e['to'] == task and e['from'] in remaining for e in result['edges'])}
        if not ready: raise ValueError('Circular dependency detected. Remove a link.')
        remaining -= ready
    return result


def local_rows(graph):
    return [row for node in graph['setup'] + graph['nodes'] for row in node['rows']]


def levels(graph, path=()):
    yield path, graph
    for node in graph['nodes']:
        if node.get('kind') == 'graph': yield from levels(node['graph'], (*path, node['id']))


def all_rows(graph):
    return [row for _, level in levels(graph) for row in local_rows(level)]


def stream_document(graph):
    return dict(graph, format=ui_stream.FORMAT, rows=local_rows(graph))


def asset_refs(graph):
    for _, level in levels(graph): yield from ui_stream.asset_refs(stream_document(level))


def assets(app, graph):
    return ui_stream.assets(app, stream_document(graph), refs=asset_refs(graph), external_sas=True)


def read_sas(app, path, name='', *, link=False):
    """Describe a graph source and resolve an explicit link to its full path."""
    ref = ui_stream.file_ref({'path': path, 'name': name}, '.sas', allow_paths=True)
    path = ref['path']
    if link:
        path = app.input_path(path, external_sas=True)
    return ui_stream.describe(app, path, ref['name'], external_sas=True)


def hydrate(app, graph):
    for ref, suffix in asset_refs(graph):
        try:
            raw = ui_stream.read_asset(app, ref, suffix, external_sas=True)
            if suffix == '.sas': ref.update(ui_stream.scan_source(ui_stream._decode(raw)))
        except (OSError, ValueError) as exc: ref['source_error'] = str(exc)
    for row in all_rows(graph):
        if row['source_kind'] == 'inline': row['analysis'] = ui_stream.scan_source(row['code'])
    return graph


def validate_saved(value):
    if isinstance(value, dict) and value.get('format') in FORMATS: return validate(value)
    from pysas import validate_graph
    return validate_graph(value)


def definition_id(value):
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False).encode('utf-8')
    return 'g_' + hashlib.sha256(canonical).hexdigest()[:48]


def migrate(app, value):
    from pysas import validate_graph
    old = validate_graph(value)
    graph = dict(format=FORMAT, id=definition_id(value), name=old['name'], workers=old['workers'], setup=[], nodes=[], edges=old['edges'])
    if old.get('connection'):
        try: graph['egp'] = ui_stream.describe(app, old['connection'])
        except (OSError, ValueError): pass
    for kind in ('setup', 'nodes'):
        for item in old[kind]:
            source = item['source']; source_id = 's_' + uuid.uuid4().hex
            row = dict(id=source_id, source_kind='file', file=None, mode='section' if item['section'] else 'lines' if item['row_start'] or item['row_end'] else 'whole',
                       section=item['section'], row_start=item['row_start'], row_end=item['row_end'], legacy_source=source['path'])
            try:
                if source['type'] == 'file': row['file'] = read_sas(app, source['path'])
                else:
                    ref = ui_stream.describe(app, source['path'])
                    program, raw = egp_extract.read_program(io.BytesIO(ui_stream.read_asset(app, ref, '.egp')), source['program_id'], limit=ui_stream.SOURCE_LIMIT)
                    with app.upload_lock:
                        with app.lock:
                            if app.storage_busy: raise ValueError('Wait for the saved-data operation to finish.')
                            app.uploading = True
                        try:
                            folder = app.tasks / 'stream-sources'; folder.mkdir(exist_ok=True)
                            target = folder / (uuid.uuid4().hex + '.sas'); target.write_bytes(raw)
                            name = egp_extract.egp_component(program['name'], limit=175)
                            selected = ui_stream.describe(app, target, name if name.lower().endswith('.sas') else name + '.sas')
                        finally: app.uploading = False
                    row.update(source_kind='egp', project=ref, programs=[dict(row, id='p_' + uuid.uuid4().hex, program_id=source['program_id'], name=program['name'], flow=program['flow'], file=selected)])
            except (OSError, ValueError): pass
            graph[kind].append(dict(id=item['id'], name=item['name'], x=item['x'], y=item['y'], rows=[row], export_tables=item['tables']))
    return hydrate(app, validate(graph))


def file_definition(value):
    """The editable graph records source paths; submitted inputs live in task folders."""
    def path_ref(ref):
        return dict(path=ref.get('origin_path') or ref['path'], name=ref['name']) if ref else None

    graph = validate(value)
    for _, level in levels(graph):
        level['format'] = FILE_FORMAT
        level['egp'] = path_ref(level['egp'])
        for row in local_rows(level):
            kind = row['source_kind']
            if kind != 'inline': row.pop('code')
            row['file'] = path_ref(row['file']) if kind == 'file' else None
            row['project'] = path_ref(row['project']) if kind == 'egp' else None
            if kind == 'egp':
                for program in row['programs']: program.pop('file')
            else: row['programs'] = []
    return graph


def write_definition(path, value):
    path.write_text(json.dumps(file_definition(value),ensure_ascii=False,indent=2),encoding='utf-8')


def import_document(app, raw):
    if len(raw) > ui_stream.JSON_LIMIT: raise ValueError('Graph JSON exceeds 128 MB.')
    value = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(value, dict): raise ValueError('Choose a PySAS graph JSON.')
    if value.get('format') in AUTHORING_FORMATS: return authoring(app, value)
    if value.get('format') == 'pysas-graph-1': return migrate(app, value)
    if 'assets' in value:
        graph = validate(value, require_checksums=True)
        ui_stream.import_assets(app, asset_refs(graph), value['assets'], external_sas=True)
        value = graph
    return refresh(app, value)


def refresh(app, value, *, execution=False):
    graph = validate(value)
    used_connections=set()
    def connections(level,path=(),owner=()):
        if not path or not level.get('inherit_connection',True):owner=path
        if any(n.get('kind')!='graph' for n in level['nodes']):used_connections.add(owner)
        for node in level['nodes']:
            if node.get('kind')=='graph':connections(node['graph'],(*path,node['id']),owner)
    if execution:connections(graph)
    for path, level in levels(graph):
        document = stream_document(level)
        inherited = bool(path and level.get('inherit_connection', True)) or (execution and path not in used_connections)
        if inherited and execution: document['egp'] = None
        # The editor may retain inactive entries while switching source types.
        document['rows'] = [dict(row) for row in document['rows']]
        for row in document['rows']:
            if row['source_kind']=='file':row.update(code='',project=None,programs=[])
            elif row['source_kind']=='inline':row.update(file=None,project=None,programs=[])
            else:
                row.update(file=None,code='')
                row['programs'] = [dict(program, file=None) for program in row['programs']]
        updated = ui_stream.refresh_document(app, document, allow_paths=True, editing=not execution, external_sas=True)
        level['egp'] = updated['egp']
        level['shared_work'] = updated['shared_work']
        for original,fresh in zip(local_rows(level),updated['rows']):
            if execution:original.update(fresh)
            elif original['source_kind']=='file':original['file']=fresh['file']
            elif original['source_kind']=='inline':original['analysis']=fresh['analysis']
            else:original.update(project=fresh['project'],programs=fresh['programs'])
    return graph


def task_document(graph, node):
    """Shared setup is source, never a separately scheduled task."""
    return dict(format=ui_stream.FORMAT, name=node['name'], egp=graph['egp'], connection_mode=graph['connection_mode'],
                server_program=graph['server_program'], shared_work=graph['shared_work'],
                rows=[row for setup in graph['setup'] for row in setup['rows']] + node['rows'],
                **{key: node[key] for key in ('export_html','export_tables','consolidate_tables')})


def selection_ids(task_id=None, task_ids=None):
    """None is a full graph. An empty/invalid selection must never mean run all."""
    if task_id is not None and task_ids is not None: raise ValueError('Choose a task or a selection, not both.')
    if task_id is not None: return [identifier(task_id)]
    if task_ids is None: return None
    if not isinstance(task_ids, list) or not 1 <= len(task_ids) <= 200:
        raise ValueError('Select 1 to 200 task cards to run.')
    ids = [identifier(key) for key in task_ids]
    if len(set(ids)) != len(ids): raise ValueError('Selected task IDs must be unique.')
    return ids


def path_ids(value=None):
    if value is None: return []
    if not isinstance(value, list) or len(value) > MAX_DEPTH: raise ValueError('Choose a valid graph level.')
    return [identifier(key) for key in value]


def graph_at(value, path):
    current = value
    for key in path_ids(path):
        node = next((n for n in current.get('nodes', []) if isinstance(n, dict) and n.get('id') == key), None)
        if not node or node.get('kind') != 'graph' or not isinstance(node.get('graph'), dict):
            raise ValueError('The selected nested graph no longer exists.')
        current = node['graph']
    return current


def record_scope(record):
    """Read old single-task history and current selected-task records."""
    return record.get('graph_task_ids') or ([record['graph_task_id']] if record.get('graph_task_id') else None)


def selected_task_paths(level, path, ids):
    """Record the exact branches reserved while the run is being prepared."""
    paths = []
    cards = 0

    def visit(nodes, prefix, selected=None):
        nonlocal cards
        if len(prefix) > MAX_DEPTH or not isinstance(nodes, list) or len(nodes) > 200:
            raise ValueError('Invalid graph level or too many cards.')
        for node in nodes:
            if not isinstance(node, dict):
                raise ValueError('Invalid task card.')
            key = identifier(node.get('id'))
            if selected is not None and key not in selected:
                continue
            cards += 1
            if cards > MAX_CARDS:
                raise ValueError('Use at most 1,000 cards across all graph levels.')
            node_path = [*prefix, key]
            if node.get('kind') == 'graph':
                child = node.get('graph')
                if not isinstance(child, dict):
                    raise ValueError('A graph card needs an inner graph.')
                if child.get('nodes'):
                    visit(child['nodes'], node_path)
                    continue
            # Include empty graph cards so a preparation error can appear there.
            paths.append(node_path)

    visit(level.get('nodes', []), path, set(ids) if ids is not None else None)
    return paths


def active_task_paths(record):
    tasks = {key: task for key, task in (record.get('tasks') or {}).items()
             if task.get('kind') not in {'preparation', 'graph'}}
    if tasks:
        return {tuple(task.get('node_path') or [key]) for key, task in tasks.items()
                if task.get('status') in ACTIVE_TASK_STATES}
    paths = record.get('graph_preparing_paths')
    if paths is not None:
        return {tuple(path) for path in paths}
    # Older active records can lack card-level state during preparation.
    path = tuple(record.get('graph_run_path') or [])
    ids = record_scope(record)
    return {path} if ids is None else {(*path, key) for key in ids}


def conflicts(commands, graph_id, ids, exclude=None, *, graph_path=None, task_paths=None):
    path = tuple(path_ids(graph_path))
    scopes = ({path} if ids is None else {(*path, key) for key in ids}) if task_paths is None else {tuple(p) for p in task_paths}
    for command in commands:
        if (command.get('id') == exclude or command.get('action') != 'task-graph'
                or command.get('graph_id') != graph_id or command.get('status') not in {'RUNNING', 'STOPPING'}):
            continue
        for active_path in active_task_paths(command):
            if any(active_path[:len(scope)] == scope or scope[:len(active_path)] == active_path for scope in scopes):
                return True
    return False


def run_name(value, task_id=None, task_ids=None, *, graph_path=None):
    name = value.get('name') or 'Graph'; current = value
    for key in path_ids(graph_path):
        node = next((n for n in current.get('nodes',[]) if n.get('id') == key), None)
        if not node or node.get('kind') != 'graph': raise ValueError('The selected nested graph no longer exists.')
        name += ' / ' + node['name']; current = node['graph']
    ids = selection_ids(task_id, task_ids)
    if task_id is not None:
        node = next((n for n in current.get('nodes', []) if n.get('id') == task_id), {})
        name += ' · ' + node.get('name', task_id)
    elif ids is not None: name += f' · {len(ids)} selected task' + ('s' if len(ids) != 1 else '')
    return name[:120]


def scope_omissions(value, ids, graph_path):
    current = value; prefix = []; result = []
    def add(level, selected):
        for edge in level['edges']:
            if edge['to'] in selected and edge['from'] not in selected:
                result.append({key:'/'.join([*prefix,edge[key]]) for key in ('from','to')})
    for key in graph_path:
        add(current,[key]);current = graph_at(current,[key]);prefix.append(key)
    if ids is not None: add(current,ids)
    return result


def execution_document(app, value, task_id=None, *, task_ids=None, graph_path=None):
    graph = validate(value); path = path_ids(graph_path); current = graph
    name = run_name(graph,task_id,task_ids,graph_path=path)
    for key in path:
        child = graph_at(current,[key]);node = next(n for n in current['nodes'] if n['id']==key)
        current['nodes'],current['edges'] = [node],[]; current = child
    if not current['nodes']: raise ValueError('Add at least one task to run.')
    ids = selection_ids(task_id, task_ids)
    if ids is not None:
        if set(ids) - {n['id'] for n in current['nodes']}: raise ValueError('Choose task cards to run. Shared setup is prepended to tasks.')
        current['nodes'] = [n for n in current['nodes'] if n['id'] in ids]
        current['edges'] = [e for e in current['edges'] if e['from'] in ids and e['to'] in ids]
    graph['name'] = name
    return refresh(app, graph,execution=True)


def effective(level, parent=None):
    result = dict(level)
    if parent:
        if level.get('inherit_connection', True):
            for key in ('egp','connection_mode','server_program'): result[key] = parent[key]
        if level.get('inherit_shared_work', True): result['shared_work'] = parent['shared_work']
    return result


def nested_task_document(level, node, path, setup):
    if not path: return task_document(level,node)
    rows = []
    for namespace,card in [*setup,(path,node)]:
        for original in card['rows']:
            row = json.loads(json.dumps(original))
            for unit in [row,*row['programs']]:
                unit['id'] = 's_' + hashlib.sha256(('/'.join([*namespace,card['id'],unit['id']])).encode()).hexdigest()[:48]
            rows.append(row)
    return dict(task_document(dict(level,setup=[]),node),rows=rows)


def prepare(app, value, task_id=None, cancelled=lambda:False, progress=lambda text:None, *, task_ids=None, graph_path=None, started=None, prepared_graph=None):
    started=time.time() if started is None else started;path=path_ids(graph_path);ids=selection_ids(task_id,task_ids)
    if cancelled():raise InterruptedError('Cancelled before submission.')
    graph=validate(prepared_graph) if prepared_graph is not None else execution_document(app,value,task_id,task_ids=task_ids,graph_path=path)
    if ids is not None and set(ids)!={n['id'] for n in graph_at(graph,path)['nodes']}:raise ValueError('Prepared tasks do not match the selected tasks.')
    raw_assets=assets(app,graph)
    timing_cache=dict(records=ui_stream.stream_history(app),samples=app.timing_samples())
    folder = run_directory(app)
    try:
        manifest=dict(name=graph['name'],graph_id=graph['id'],started=started,workers=graph['workers'],mode='task' if task_id is not None else 'selection' if ids is not None else 'subgraph' if path else 'graph',
                      graph_path=path,selected_task_ids=ids,external_prerequisites=scope_omissions(validate(value),ids,path),tasks=[])
        root_ids={n['id'] for n in graph['nodes']};keys={};groups=[];count=0
        total=sum(n.get('kind')!='graph' for _,g in levels(graph) for n in g['nodes'])
        def key_for(node_path):
            if len(node_path)==1:return node_path[0]
            salt='';key='g_'+hashlib.sha256(('/'.join(node_path)+salt).encode()).hexdigest()[:48]
            while key in root_ids:salt+='!';key='g_'+hashlib.sha256(('/'.join(node_path)+salt).encode()).hexdigest()[:48]
            return key
        for prefix,level in levels(graph):
            for node in level['nodes']:keys[(*prefix,node['id'])]=key_for((*prefix,node['id']))
        def build(level,prefix=(),labels=(),parent=None,destination=folder,parent_context=None,inherited=()):
            nonlocal count
            context=effective(level,parent_context);setup=[*inherited,*[(prefix,n) for n in level['setup']]]
            if not level['nodes']:raise ValueError(' / '.join(labels or (level['name'],))+': add at least one task to the graph.')
            if any(not card['rows'] for _,card in setup):raise ValueError('Complete every shared setup card before running.')
            for index,node in enumerate(level['nodes'],1):
                if cancelled():raise InterruptedError('Cancelled before submission.')
                node_path=(*prefix,node['id']);key=keys[node_path];group=node.get('kind')=='graph'
                # Keep deep Windows EG paths short. Runtime IDs remain based on
                # logical node paths; the frozen plan maps them to these folders.
                component=f'node_{index:03d}' if prefix else f'graph_{index:03d}' if group and len(node['id'])>16 else 'task_'+node['id']
                target=(destination if prefix else destination/'tasks')/component
                definition=dict(task_id=key,program=node['name'],depends_on=[keys[(*prefix,e['from'])] for e in level['edges'] if e['to']==node['id']],path=target.relative_to(folder).as_posix(),
                    kind='graph' if group else 'task',parent_id=parent,node_path=list(node_path),label_path=[*labels,node['name']],stream_task=not group,setup=[dict(program=n['name']) for _,n in setup])
                manifest['tasks'].append(definition)
                if group:
                    target.mkdir(parents=True);definition.update(workers=node['graph']['workers'],estimate=None)
                    groups.append((definition,node['graph'],target));build(node['graph'],node_path,(*labels,node['name']),key,target,context,setup)
                else:
                    if not context['egp']:raise ValueError(' / '.join([*labels,node['name']])+': choose a connection EGP in Graph settings before running.')
                    if not node['rows']:raise ValueError(node['name']+': add at least one source card.')
                    count+=1;progress(f'Preparing task {count}/{total} · '+ ' / '.join([*labels,node['name']]))
                    _,_,forecast=ui_stream.prepare(app,nested_task_document(context,node,prefix,setup),destination=target,timing_cache=timing_cache,raw_assets=raw_assets)
                    definition['estimate']=forecast
        build(graph)
        write_definition(folder/'task-graph.json', graph if path or ids is not None else value)
        if path or ids is not None:
            write_definition(folder/'graph-definition.json', value)
        (folder/'task-graph-plan.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
        for definition,child,target in groups:
            descendants=[dict(t,path=(folder/t['path']).relative_to(target).as_posix()) for t in manifest['tasks'] if t['node_path'][:len(definition['node_path'])]==definition['node_path'] and t['task_id']!=definition['task_id']]
            local=dict(name=definition['program'],graph_id=child['id'],workers=child['workers'],root_parent=definition['task_id'],tasks=descendants,mode='graph',started=None,graph_path=definition['node_path'])
            (target/'task-graph-plan.json').write_text(json.dumps(local,ensure_ascii=False,indent=2),encoding='utf-8')
            write_definition(target/'graph-definition.json', child)
        return folder,graph,manifest
    except BaseException:
        shutil.rmtree(folder);raise


def run_directory(app):
    folder = app.tasks / 'schedules' / (datetime.now().strftime('%Y%m%d_%H%M%S') + '__graph_' + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    return folder


def saved_member(folder, relative):
    path = folder / relative
    resolved = path.resolve()
    if resolved == folder or not resolved.is_relative_to(folder) or any(
        parent.is_symlink() for parent in (path, *path.parents) if parent.is_relative_to(folder)
    ):
        raise ValueError('A graph snapshot contains a path outside its run folder.')
    return resolved


def saved_json(folder, name):
    return json.loads(saved_member(folder, name).read_text(encoding='utf-8'))


def saved_status(folder):
    status = saved_member(folder, 'status.txt')
    if not status.is_file(): return {}
    with status.open(encoding='utf-8', errors='replace') as source:
        values = dict(line.split('=', 1) for line in source.read(16384).splitlines() if '=' in line)
    try:
        started = datetime.fromisoformat(values['started']).timestamp()
    except (KeyError, ValueError, OverflowError):
        started = None
    try:
        elapsed = float(values['elapsed_seconds'])
    except (KeyError, ValueError):
        elapsed = None
    finished = started + elapsed if started is not None and elapsed is not None else status.stat().st_mtime
    return dict(name=values.get('source'), status=values.get('status'), elapsed=elapsed, finished=finished)


def saved_results(app):
    """Index completed task folders independently of the recent commands window."""
    from pysas import safe_name
    from ui_storage import FINISHED

    latest, successes, names = {}, {}, {}

    def remember(folder, task, graph_id=None, node_path=(), *, kind='task'):
        status = task.get('status')
        name = task.get('program') or task.get('name')
        elapsed, finished = task.get('elapsed'), task.get('finished')
        if finished is None and isinstance(task.get('started'), (int, float)) and isinstance(elapsed, (int, float)):
            finished = task['started'] + max(0, elapsed - task.get('elapsed_base', 0))
        if finished is None or 'reused_elapsed' in task or status is None:
            disk = saved_status(folder)
            finished = disk.get('finished') or finished
            elapsed = elapsed if elapsed is not None else disk.get('elapsed')
            status = status or disk.get('status')
            name = name or disk.get('name')
        if status not in FINISHED or not isinstance(name, str) or not name.strip() or not folder.is_dir(): return
        if type(finished) not in (int, float) or not math.isfinite(finished): finished = folder.stat().st_mtime
        if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0: elapsed = None
        record = dict(name=name, kind=kind, status=status, elapsed=elapsed, finished=finished, path=app.relative(folder))

        def newer(table, key):
            if key not in table or finished > table[key]['finished']: table[key] = record

        if graph_id and node_path: newer(latest, (graph_id, tuple(node_path), kind))
        if status == 'SUCCESS':
            if graph_id and node_path: newer(successes, (graph_id, tuple(node_path), kind))
            newer(names, (kind, name.strip().casefold()))

    for folder, run_kind in app.run_directories():
        try:
            if (folder/'task-graph-plan.json').is_file():
                plan = saved_json(folder, 'task-graph-plan.json')
                result_file = folder/'graph-result.json'
                result = saved_json(folder, 'graph-result.json') if result_file.is_file() else {}
                actual = {t['task_id']:t for t in result.get('tasks', [])}
                for task in plan['tasks']:
                    try:
                        member = saved_member(folder, task['path'])
                        remember(member, actual.get(task['task_id'], task), plan['graph_id'], task['node_path'], kind=task.get('kind','task'))
                    except (OSError, ValueError, KeyError, TypeError): continue
                if plan.get('root_parent') and result:
                    record = dict(result, name=plan.get('card_name') or plan['name'].rsplit(' / ',1)[-1], finished=result_file.stat().st_mtime)
                    remember(folder, record, plan['graph_id'], plan.get('graph_path'), kind='graph')
            elif run_kind == 'file':
                remember(folder, saved_status(folder))
            elif (folder/'run_summary.csv').is_file():
                with saved_member(folder, 'run_summary.csv').open(encoding='utf-8-sig', errors='replace', newline='') as source:
                    for task in csv.DictReader(source):
                        if task.get('status') != 'SUCCESS' or not task.get('task_id'): continue
                        member = saved_member(folder, 'tasks/'+safe_name(task['task_id']))
                        if member.is_dir(): remember(member, dict(task, elapsed=None))
        except (OSError, ValueError, KeyError, TypeError): continue
    return latest, successes, names


def card_history(app, data):
    graph_id = identifier(data.get('graph_id'))
    cards = data.get('cards')
    if not isinstance(cards, list) or len(cards) > 200: raise ValueError('Choose cards from a single graph level.')
    queries = []
    for card in cards:
        if not isinstance(card, dict): raise ValueError('Choose a valid card.')
        path, kind = card.get('path'), card.get('kind')
        if not isinstance(path, list) or not 1 <= len(path) <= MAX_DEPTH+1 or kind not in ('task','graph'):
            raise ValueError('Choose a valid card path and kind.')
        queries.append((tuple(identifier(part) for part in path), kind, ui_stream.label(card.get('name','')).casefold()))

    listing = app.cached_listing('graph-results', lambda:saved_results(app), 30)
    if not listing: return {'cards': [], 'loading': True}
    latest, successes, names = listing
    def existing(record):
        try:
            return record if record and app.resolve(record['path']).is_dir() else None
        except (OSError, ValueError):
            return None

    results = []
    for path, kind, name in queries:
        key = (graph_id, path, kind)
        last = existing(latest.get(key))
        success = existing(successes.get(key))
        match = 'card' if success else 'name'
        if not success: success = existing(names.get((kind, name)))
        if last or success:
            results.append(dict(path=path, latest=last, success=dict(success, match=match) if success else None))
    return {'cards': results, 'loading': False}


def can_continue(folder, status):
    return status in {'FAILED', 'CANCELLED'} and all(
        (folder / name).is_file() for name in ('graph-result.json', 'task-graph-plan.json')
    )


def continuation(app, relative, *, restart=False):
    """Read the exact branch that ran, including the state of its finished children."""
    root = app.run_folder(relative)
    if not root or not (root / 'task-graph.json').is_file():
        raise ValueError('Choose a saved graph run or a nested graph card.')
    root = root.resolve()
    previous = app.resolve(relative)
    original = saved_json(root, 'task-graph-plan.json')
    scope = path_ids(original.get('graph_path'))
    workers = original['workers']
    name = original['name']
    if previous != root:
        card = next((task for task in original['tasks'] if task.get('kind') == 'graph'
                     and saved_member(root, task['path']) == previous), None)
        if card is None: raise ValueError('Choose a nested graph card from this run.')
        scope = path_ids(card['node_path'])
        name = (' / '.join([name, *card['label_path']]))[:120]
        for ancestor in original['tasks']:
            if ancestor.get('kind') == 'graph' and scope[:len(ancestor['node_path'])] == ancestor['node_path']:
                workers = min(workers, ancestor['workers'])
    plan = saved_json(previous, 'task-graph-plan.json')
    result = saved_json(previous, 'graph-result.json')
    if result['status'] not in ({'FAILED', 'CANCELLED', 'SUCCESS'} if restart else {'FAILED', 'CANCELLED'}):
        raise ValueError('Only a finished graph with an error or cancellation can be continued.')
    records = {task['task_id']: task for task in result['tasks']}
    for task in plan['tasks']:
        if task.get('kind') == 'graph':
            child = saved_json(saved_member(previous, task['path']), 'graph-result.json')
            records.update((item['task_id'], item) for item in child['tasks'])

    retained = set()
    for task in reversed(plan['tasks']):
        key = task['task_id']
        if restart or records.get(key, {}).get('status') != 'SUCCESS': continue
        if task.get('kind') == 'graph' and any(
            child['task_id'] not in retained for child in plan['tasks'] if child.get('parent_id') == key
        ): continue
        retained.add(key)
    with app.lock:
        root_key = app.history_key(app.relative(root))
        graph_id = next((c['graph_id'] for c in app.commands.values()
                         if c.get('graph_id') and app.history_key(c.get('path')) == root_key), original['graph_id'])
    return dict(root=root, previous=previous, plan=plan, scope=scope, graph_id=graph_id, name=name,
                workers=workers, records=records, retained=retained, restart=restart,
                elapsed=0 if restart else result['elapsed'], parts=1 if restart else result.get('parts', 1) + 1)


def prepare_retry(app, before, target):
    """Refresh linked SAS paths and reuse the other frozen stream inputs."""
    document = ui_stream.validate(saved_json(before, 'stream-plan.json')['document'])
    changes = []
    for ref, suffix in ui_stream.asset_refs(document):
        ref['path'] = str(saved_member(before, ref['path']))
        if suffix != '.sas' or not ref.get('origin_path'): continue
        fresh = read_sas(app, ref['origin_path'], ref['name'])
        if fresh['sha256'] != ref['sha256']:
            ref.update(fresh)
            if ref['name'] not in changes: changes.append(ref['name'])
    if changes:
        raw_assets = ui_stream.assets(app, document, external_sas=True)
        _, _, estimate = ui_stream.prepare(app, document, destination=target, raw_assets=raw_assets)
        return dict(estimate=estimate, refreshed_sources=changes)
    target.mkdir(parents=True)
    for name in ('source.sas', 'stream.json', 'stream-plan.json'):
        shutil.copy2(saved_member(before, name), target / name)
    for ref, _ in ui_stream.asset_refs(document):
        path = saved_member(before, ref['path'])
        output = target / path.relative_to(before)
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, output)
    return {}


def prepare_continuation(app, prior, started, cancelled, progress):
    """Keep successful artifacts and retry the remaining frozen submissions in a new folder."""
    from ui_data import safe_files

    source = prior['previous']
    plan = dict(prior['plan'], name=prior['name'], graph_id=prior['graph_id'], graph_path=prior['scope'],
                workers=prior['workers'], started=started, mode='restart' if prior['restart'] else 'continue',
                elapsed_base=prior['elapsed'], parts=prior['parts'], continued_from='' if prior['restart'] else app.relative(source),
                tasks=[])
    if plan.get('root_parent'): plan['card_name'] = prior['plan'].get('card_name') or prior['plan']['name']
    folder = run_directory(app)
    try:
        write_definition(folder/'task-graph.json', saved_json(prior['root'], 'task-graph.json'))
        if (source / 'graph-definition.json').is_file():
            write_definition(folder/'graph-definition.json', saved_json(source, 'graph-definition.json'))
        for index, task in enumerate(prior['plan']['tasks'], 1):
            if cancelled(): raise InterruptedError('Cancelled before submission.')
            definition = {key: value for key, value in task.items() if key not in {'reused_elapsed', 'elapsed_base', 'refreshed_sources'}}
            plan['tasks'].append(definition)
            key = task['task_id']
            before = saved_member(source, task['path'])
            target = saved_member(folder, task['path'])
            previous = prior['records'].get(key, {})
            elapsed = previous.get('elapsed') or 0
            progress(f'Preparing card {index}/{len(prior["plan"]["tasks"])} · {task["program"]}')
            if key in prior['retained']: definition['reused_elapsed'] = elapsed
            if task.get('kind') == 'graph':
                target.mkdir(parents=True)
                if not prior['restart'] and key not in prior['retained']: definition['elapsed_base'] = elapsed
                names = ['task-graph-plan.json']
                write_definition(target/'graph-definition.json', saved_json(before, 'graph-definition.json'))
                if key in prior['retained']: names += ['run.log', 'run_summary.csv', 'graph-result.json', 'status.txt']
                for name in names:
                    shutil.copy2(saved_member(before, name), target / name)
            elif key in prior['retained']:
                if not all(saved_member(before, name).is_file() for name in ('run.log', 'stream-result.json', 'stream-plan.json', 'source.sas')):
                    raise ValueError(f'{task["program"]}: the successful task’s saved files are missing. Restore its run folder before continuing.')
                target.mkdir(parents=True)
                for file in safe_files(before):
                    if cancelled(): raise InterruptedError('Cancelled before submission.')
                    if file.name == '_cancel.request': continue
                    output = target / file.relative_to(before)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(file, output)
            else:
                definition.update(prepare_retry(app, before, target))
        (folder / 'task-graph-plan.json').write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding='utf-8')
        return folder, dict(id=plan['graph_id'], name=plan['name']), plan
    except BaseException:
        shutil.rmtree(folder)
        raise


def authoring(app, value):
    """Bind AI/human-authored paths and keep the same identity on subsequent opens."""
    graph = json.loads(json.dumps(value))
    def bind(value,suffix):
        if not value:return None
        return ui_stream.file_ref({'path': value} if isinstance(value, str) else value, suffix, allow_paths=True)
    def visit(level,depth=0):
        if not isinstance(level,dict) or depth>MAX_DEPTH:raise ValueError('Graphs can be nested up to 8 levels deep.')
        if 'id' not in level: level['id'] = definition_id(level)
        level['format']=FORMAT;level['egp']=bind(level.get('egp'),'.egp')
        for kind in ('setup','nodes'):
            if not isinstance(level.get(kind,[]),list):raise ValueError('Use a list of '+kind+' cards.')
            for index,node in enumerate(level.get(kind,[])):
                if not isinstance(node,dict):raise ValueError('Invalid task card.')
                node.setdefault('x',(index%4)*374);node.setdefault('y',(index//4)*223)
                if node.get('kind')=='graph':
                    if kind=='setup':raise ValueError('Shared setup cannot contain graph cards.')
                    visit(node.get('graph'),depth+1);continue
                for row in node.get('rows',[]):
                    if not isinstance(row,dict):raise ValueError('Invalid source card.')
                    row.setdefault('id','s_'+uuid.uuid4().hex);row.setdefault('source_kind','file');row.setdefault('programs',[])
                    if row.get('file'):row['file']=bind(row['file'],'.sas')
                    if row.get('project'):row['project']=bind(row['project'],'.egp')
                    if row['source_kind']=='egp':raise ValueError('Select embedded EGP programs in the editor and save the graph JSON.')
    visit(graph)
    return refresh(app,graph)
