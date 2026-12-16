"""Nested graph gates, bounded concurrency, inherited setup and portable snapshots."""
import copy
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

import test_task_graph_execution as fixtures
from test_task_graph import legacy_portable
import ui_task_graph as graph
import ui_stream


class NestedGraphTests(unittest.TestCase):
    setUp=fixtures.TaskGraphExecutionTests.setUp
    tearDown=fixtures.TaskGraphExecutionTests.tearDown
    output=fixtures.TaskGraphExecutionTests.output
    result=fixtures.TaskGraphExecutionTests.result
    run_graph=fixtures.TaskGraphExecutionTests.run_graph

    def group(self,key,nodes=None,edges=(),workers=2,setup=()):
        child=dict(format=graph.FORMAT,id=key+'_graph',name=key,egp=None,workers=workers,setup=list(setup),nodes=nodes or [fixtures.task('A'),fixtures.task('B')],edges=list(edges),inherit_connection=True,inherit_shared_work=True)
        return dict(id=key,name=key,kind='graph',rows=[],graph=child)

    def test_container_waits_for_parent_and_releases_downstream_only_after_all_inner_tasks(self):
        value=copy.deepcopy(self.value);inner_setup=dict(id='Setup',name='Inner setup',rows=[dict(id='libs',source_kind='inline',code='%put inner_setup;')])
        value['nodes']=[fixtures.task('A'),self.group('G',edges=[{'from':'A','to':'B'}],setup=[inner_setup]),fixtures.task('Z')]
        value['edges']=[{'from':'A','to':'G'},{'from':'G','to':'Z'}]
        folder,_,plan=graph.prepare(self.app,value);by_path={str((folder/t['path']).resolve()):t for t in plan['tasks']};completed=set();lock=threading.Lock()
        def runner(project,source,destination,**options):
            task=by_path[str(source.parent)];path=tuple(task['node_path']);code=source.read_text(encoding='utf-8')
            with lock:
                if path==('G','A'):self.assertIn(('A',),completed)
                if path==('G','B'):self.assertIn(('G','A'),completed)
                if path==('Z',):self.assertTrue({('G','A'),('G','B')}<=completed)
                completed.add(path)
            if path[0]=='G':self.assertLess(code.index('%let lib_token'),code.index('%put inner_setup'));self.assertLess(code.index('%put inner_setup'),code.index('%put task_'))
            return self.output(destination)
        rc,events=self.run_graph(folder,runner);self.assertEqual(rc,0);self.assertEqual(len(completed),4)
        states={tuple(t['node_path']):t['status'] for t in self.result(folder)['tasks']};self.assertEqual(states[('G',)],'SUCCESS')
        starts=[e for e in events if e['event']=='start'];self.assertEqual(sum(e['kind']=='graph' for e in starts),1);self.assertEqual(sum(e['kind']=='task' for e in starts),4)
        detail=self.app.details(self.app.relative(folder));self.assertEqual({t['task_id'] for t in detail['tasks']},{'A','G','Z'})
        group_task=next(t for t in detail['tasks'] if t['task_id']=='G');inner=self.app.details(group_task['path']);self.assertEqual({t['program'] for t in inner['tasks']},{'A','B'});self.assertTrue(all(self.app.resolve(t['path']).is_dir() for t in inner['tasks']))
        log=(folder/'run.log').read_text(encoding='utf-8');self.assertEqual(log.count('Submitted as one SAS program'),4);self.assertIn('G / A',next(f['log_label'] for f in detail['files'] if '/task_G/' in f['path'] and f['name'].endswith('sas.log')))

    def test_nested_graphs_share_global_slots_and_respect_local_limits(self):
        value=copy.deepcopy(self.value);value['workers']=3;value['setup']=[];value['edges']=[]
        value['nodes']=[self.group('One',nodes=[fixtures.task(k) for k in 'AB'],workers=1),self.group('Two',nodes=[fixtures.task(k) for k in 'ABC'],workers=2)]
        folder,_,plan=graph.prepare(self.app,value);mapping={str((folder/t['path']).resolve()):t['node_path'][0] for t in plan['tasks']};barrier=threading.Barrier(3);lock=threading.Lock();active={'One':0,'Two':0};peak={'One':0,'Two':0,'total':0};entered=[0]
        def runner(project,source,destination,**options):
            group=mapping[str(source.parent)]
            with lock:
                active[group]+=1;peak[group]=max(peak[group],active[group]);peak['total']=max(peak['total'],sum(active.values()));entered[0]+=1;first=entered[0]<=3
            if first:barrier.wait(3)
            time.sleep(.02)
            with lock:active[group]-=1
            return self.output(destination)
        self.assertEqual(self.run_graph(folder,runner)[0],0);self.assertEqual(peak,dict(One=1,Two=2,total=3))

    def test_inner_failure_blocks_outer_dependents_but_independent_branches_finish(self):
        value=copy.deepcopy(self.value);value['nodes']=[self.group('G',nodes=[fixtures.task(k) for k in 'ABC'],edges=[{'from':'A','to':'B'}]),fixtures.task('After'),fixtures.task('Independent')];value['edges']=[{'from':'G','to':'After'}]
        folder,_,plan=graph.prepare(self.app,value);mapping={str((folder/t['path']).resolve()):tuple(t['node_path']) for t in plan['tasks']};called=[]
        def runner(project,source,destination,**options):
            path=mapping[str(source.parent)];called.append(path);return self.output(destination,'SAS_ERROR' if path==('G','A') else 'SUCCESS','ERROR: inner fixture' if path==('G','A') else '')
        self.assertEqual(self.run_graph(folder,runner)[0],1);states={tuple(t['node_path']):t['status'] for t in self.result(folder)['tasks']}
        self.assertEqual(states[('G',)],'FAILED');self.assertEqual(states[('G','B')],'BLOCKED_DEPENDENCY');self.assertEqual(states[('After',)],'BLOCKED_DEPENDENCY');self.assertEqual(states[('Independent',)],'SUCCESS');self.assertEqual(states[('G','C')],'SUCCESS')
        self.assertNotIn(('G','B'),called);self.assertNotIn(('After',),called)

    def test_stopping_one_graph_cancels_its_descendants_and_preserves_independent_work(self):
        value=copy.deepcopy(self.value);value['nodes']=[self.group('G',edges=[{'from':'A','to':'B'}]),fixtures.task('After'),fixtures.task('Independent')];value['edges']=[{'from':'G','to':'After'}]
        folder,_,plan=graph.prepare(self.app,value);mapping={str((folder/t['path']).resolve()):tuple(t['node_path']) for t in plan['tasks']};called=[]
        def runner(project,source,destination,**options):
            path=mapping[str(source.parent)];called.append(path)
            if path==('G','A'):
                (folder/'tasks/task_G/_cancel.request').touch();deadline=time.monotonic()+3
                while not options['cancel_file'].is_file() and time.monotonic()<deadline:time.sleep(.01)
                self.assertTrue(options['cancel_file'].is_file());return self.output(destination,'CANCELLED')
            return self.output(destination)
        self.assertEqual(self.run_graph(folder,runner)[0],1);states={tuple(t['node_path']):t['status'] for t in self.result(folder)['tasks']}
        self.assertEqual(states[('G',)],'CANCELLED');self.assertEqual(states[('G','B')],'CANCELLED');self.assertEqual(states[('After',)],'BLOCKED_DEPENDENCY');self.assertEqual(states[('Independent',)],'SUCCESS')

    def test_nested_manual_selection_keeps_ancestor_setup_and_exact_scope(self):
        value=copy.deepcopy(self.value);value['nodes']=[fixtures.task('Before'),self.group('G',nodes=[fixtures.task(k) for k in 'ABC'],edges=[{'from':'A','to':'B'},{'from':'B','to':'C'}])];value['edges']=[{'from':'Before','to':'G'}]
        folder,_,plan=graph.prepare(self.app,value,task_ids=['B','C'],graph_path=['G']);self.assertEqual({tuple(t['node_path']) for t in plan['tasks']},{('G',),('G','B'),('G','C')})
        self.assertEqual(plan['external_prerequisites'],[{'from':'Before','to':'G'},{'from':'G/A','to':'G/B'}])
        self.assertEqual(self.run_graph(folder,lambda p,s,d,**o:self.output(d))[0],0)
        for task in plan['tasks']:
            if task['kind']=='task':self.assertIn('%let lib_token',(folder/task['path']/'source.sas').read_text(encoding='utf-8'))
        running=dict(id='active',action='task-graph',graph_id='execution',status='RUNNING',graph_run_path=['G'],graph_task_ids=['B'])
        self.assertTrue(graph.conflicts([running],'execution',None));self.assertTrue(graph.conflicts([running],'execution',['G']))
        self.assertFalse(graph.conflicts([running],'execution',['Before']));self.assertTrue(graph.conflicts([running],'execution',None,graph_path=['G']))
        self.assertFalse(graph.conflicts([running],'execution',['C'],graph_path=['G']))

    def test_portable_nested_sources_round_trip_and_validate_every_level(self):
        source=self.root/'nested.sas';source.write_text('%put nested_file;',encoding='utf-8');value=copy.deepcopy(self.value)
        group=self.group('G');group['graph']['nodes'][0]['rows']=[dict(id='file',file=ui_stream.describe(self.app,source))];value['nodes']=[group];value['edges']=[]
        raw=legacy_portable(self.app,value);source.unlink();restored=graph.import_document(self.app,raw)
        self.assertEqual(restored['nodes'][0]['kind'],'graph');ref=restored['nodes'][0]['graph']['nodes'][0]['rows'][0]['file'];self.assertNotIn('origin_path',ref)
        self.assertEqual(ui_stream.read_asset(self.app,ref,'.sas'),b'%put nested_file;');self.assertEqual(self.run_graph(graph.prepare(self.app,restored)[0],lambda p,s,d,**o:self.output(d))[0],0)
        invalid=copy.deepcopy(value);invalid['nodes'][0]['graph']['edges']=[{'from':'A','to':'B'},{'from':'B','to':'A'}]
        with self.assertRaisesRegex(ValueError,'Circular'):graph.validate(invalid)
        invalid=copy.deepcopy(value);invalid['setup']=[invalid['nodes'][0]]
        with self.assertRaisesRegex(ValueError,'Shared setup'):graph.validate(invalid)
        invalid=copy.deepcopy(self.value)
        for i in range(9):invalid=dict(format=graph.FORMAT,id='level'+str(i),name='Deep',nodes=[dict(id='G',name='G',kind='graph',graph=invalid)],setup=[],edges=[])
        with self.assertRaisesRegex(ValueError,'8 levels'):graph.validate(invalid)

    def test_explicit_inner_connection_and_work_options_override_parent_defaults(self):
        import shutil
        value=copy.deepcopy(self.value);group=self.group('G');value['nodes']=[group];value['edges']=[]
        other=self.root/'other.egp';shutil.copy2(self.project,other);child=group['graph'];child.update(inherit_connection=False,egp=ui_stream.describe(self.app,other),server_program='Explicit server',inherit_shared_work=False,shared_work=dict(enabled=False,path='',libref='VDI'));self.project.unlink()
        folder,_,_=graph.prepare(self.app,value)
        def runner(project,source,destination,**options):
            self.assertEqual(options['server_program'],'Explicit server');self.assertEqual(project.read_bytes(),other.read_bytes());self.assertNotIn('options user=',source.read_text(encoding='utf-8'));return self.output(destination)
        self.assertEqual(self.run_graph(folder,runner)[0],0)

    def test_nested_timings_are_reused_and_forecast_respects_container_limits(self):
        import ui_data
        value=copy.deepcopy(self.value);value['nodes']=[self.group('G',workers=1)];value['edges']=[]
        folder,_,_=graph.prepare(self.app,value);self.run_graph(folder,lambda p,s,d,**o:self.output(d));_,_,again=graph.prepare(self.app,value)
        self.assertTrue(all(t['estimate']['samples']==1 for t in again['tasks'] if t['kind']=='task'))
        definitions=[dict(key='G',kind='graph',workers=1,parent_id=None,status='PENDING',depends_on=[]),dict(key='A',kind='task',parent_id='G',status='PENDING',depends_on=[],estimate=dict(seconds=10)),dict(key='B',kind='task',parent_id='G',status='PENDING',depends_on=[],estimate=dict(seconds=20)),dict(key='C',kind='task',parent_id=None,status='PENDING',depends_on=[],estimate=dict(seconds=5)),dict(key='D',kind='task',parent_id=None,status='PENDING',depends_on=['G'],estimate=dict(seconds=7))]
        command=dict(action='task-graph',status='RUNNING',workers=2,tasks={t['key']:t for t in definitions})
        result=ui_data.remaining_work([command],[],[],100);self.assertEqual(result['seconds'],37);self.assertEqual(result['unknown'],0)
        definitions[1]['estimate']['seconds']=None;result=ui_data.remaining_work([command],[],[],100);self.assertEqual(result['seconds'],27);self.assertEqual(result['unknown'],1)

    def test_nested_worker_handoff_replay_and_offline_inspectors(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import patch
        import graph_worker
        import pysas_ui as ui
        value=copy.deepcopy(self.value);value['nodes']=[self.group('G'),fixtures.task('Unused')];value['edges']=[]
        class Process:
            stdin=None
            def poll(self):return 0
            def wait(self):return 0
        def popen(command,**options):
            with patch.dict(os.environ,options['env']),patch('sys.stdout',new=io.StringIO()):self.assertEqual(graph_worker.execute(Path(command[3]),lambda p,s,d,**o:self.output(d)),0)
            return Process()
        platform=SimpleNamespace(name='nt',environ=os.environ,path=os.path)
        with patch('ui_launch.os',platform),patch('pysas_ui.os',platform),patch.object(ui.subprocess,'CREATE_NEW_PROCESS_GROUP',512,create=True),patch.object(ui.subprocess,'CREATE_NO_WINDOW',134217728,create=True),patch('pysas_ui.subprocess.Popen',side_effect=popen):
            result=self.app.launches.start(dict(action='task-graph',graph=value,graph_path=['G'],task_ids=['A']))
            deadline=time.monotonic()+8
            while (self.app.launches.working() or self.app.processes) and time.monotonic()<deadline:time.sleep(.01)
            item=self.app.commands[result['id']];self.assertEqual(item['status'],'SUCCESS',item.get('message'));self.assertEqual(item['graph_run_path'],['G']);self.assertEqual(len(item['tasks']),2)
            root=self.app.command_details(item['id']);self.assertEqual(len(root['tasks']),1);self.assertEqual(root['tasks'][0]['kind'],'graph')
            inner=self.app.details(root['tasks'][0]['path']);self.assertEqual(len(inner['tasks']),1);self.assertEqual(inner['tasks'][0]['status'],'SUCCESS');self.assertEqual(inner['command_id'],item['id'])
            replay=self.app.launches.replay(dict(command=item['id'],mode='again'));deadline=time.monotonic()+8
            while (self.app.launches.working() or self.app.processes) and time.monotonic()<deadline:time.sleep(.01)
            again=self.app.commands[replay['id']];self.assertEqual(again['status'],'SUCCESS',again.get('message'));self.assertEqual(again['graph_run_path'],['G']);self.assertEqual(again['graph_task_ids'],['A'])
        self.app.commands.clear();offline=self.app.details(root['tasks'][0]['path']);self.assertEqual(len(offline['tasks']),1);self.assertEqual(offline['status'],'SUCCESS');self.assertTrue(self.app.resolve(offline['tasks'][0]['path']).is_dir())

    def test_completed_inner_log_is_ready_while_outer_work_is_running(self):
        value=copy.deepcopy(self.value);value['nodes']=[self.group('G',nodes=[fixtures.task('A')]),fixtures.task('Independent')];value['edges']=[];value['workers']=2
        folder,_,plan=graph.prepare(self.app,value);mapping={str((folder/t['path']).resolve()):tuple(t['node_path']) for t in plan['tasks']}
        def runner(project,source,destination,**options):
            if mapping[str(source.parent)]==('Independent',):
                summary=folder/'tasks/task_G/run_summary.csv';deadline=time.monotonic()+3
                while not summary.is_file() and time.monotonic()<deadline:time.sleep(.01)
                self.assertTrue(summary.is_file());self.assertIn('SUCCESS',summary.read_text(encoding='utf-8'));self.assertIn('--- SAS log ---',(summary.parent/'run.log').read_text(encoding='utf-8'))
                detail=self.app.details(self.app.relative(summary.parent));self.assertEqual(detail['status'],'SUCCESS')
            return self.output(destination)
        self.assertEqual(self.run_graph(folder,runner)[0],0)

    def test_graph_history_recovers_saved_results_and_keeps_success_after_failure(self):
        from unittest.mock import patch

        value=copy.deepcopy(self.value);value['nodes']=[self.group('G',[fixtures.task('Leaf')])];value['edges']=[]
        original,_,_=graph.prepare(self.app,value)
        self.assertEqual(self.run_graph(original,lambda p,s,d,**o:self.output(d))[0],0)
        failed,_,_=graph.prepare(self.app,value)
        self.assertEqual(self.run_graph(failed,lambda p,s,d,**o:self.output(d,'SAS_ERROR','ERROR: fixture'))[0],1)
        for folder,began in ((original,100),(failed,200)):
            result=self.result(folder)
            for record in result['tasks']: record.update(started=began,elapsed=25)
            (folder/'graph-result.json').write_text(json.dumps(result),encoding='utf-8')
        # These run folders can also be present after copying Tasks to another installation.
        self.assertFalse(self.app.commands)
        queries=[dict(path=['G','Leaf'],name='Leaf',kind='task'),dict(path=['new'],name='leaf',kind='task'),dict(path=['G'],name='G',kind='graph'),dict(path=['other'],name='G',kind='task')]
        with patch.object(self.app,'cached_listing',side_effect=lambda name,load,ttl:load()):
            results=graph.card_history(self.app,dict(graph_id=value['id'],cards=queries))
        cards={tuple(card['path']):card for card in results['cards']}
        leaf=cards['G','Leaf'];self.assertEqual(leaf['latest']['status'],'SAS_ERROR')
        self.assertEqual(leaf['success']['status'],'SUCCESS');self.assertEqual(leaf['success']['match'],'card')
        self.assertEqual(leaf['success']['elapsed'],25);self.assertEqual(leaf['success']['finished'],125)
        self.assertTrue(self.app.resolve(leaf['success']['path']).is_dir())
        self.assertEqual(cards['new',]['success']['match'],'name');self.assertIsNone(cards['new',]['latest'])
        self.assertEqual(cards['G',]['latest']['status'],'FAILED');self.assertNotIn(('other',),cards)

    def test_graph_history_includes_tasks_across_separate_partial_runs(self):
        from unittest.mock import patch

        value = copy.deepcopy(self.value)
        value['nodes'] = [self.group('G', [fixtures.task('Extract'), fixtures.task('Save')],
                                     edges=[{'from': 'Extract', 'to': 'Save'}])]
        value['edges'] = []
        for key, began, elapsed in [('Extract', 100, 120), ('Save', 1000, 30)]:
            folder, _, _ = graph.prepare(self.app, value, task_ids=[key], graph_path=['G'])
            self.assertEqual(self.run_graph(folder, lambda p, s, d, **o: self.output(d))[0], 0)
            result = self.result(folder)
            for record in result['tasks']:
                record.update(started=began, elapsed=elapsed)
            (folder/'graph-result.json').write_text(json.dumps(result), encoding='utf-8')

        queries = [
            dict(path=['G'], name='G', kind='graph'),
            *[dict(path=['G', key], name=key, kind='task') for key in ('Extract', 'Save')],
            *[dict(path=['Other', f'Task{i}'], name=f'Task{i}', kind='task') for i in range(200)],
        ]
        with patch.object(self.app, 'cached_listing', side_effect=lambda name, load, ttl: load()):
            results = graph.card_history(self.app, dict(graph_id=value['id'], cards=queries))
        successes = {tuple(card['path']): card['success'] for card in results['cards']}
        self.assertEqual(successes['G',]['elapsed'], 30)
        self.assertEqual(successes['G', 'Extract']['elapsed'], 120)
        self.assertEqual(successes['G', 'Save']['elapsed'], 30)
        self.assertTrue(all(success['match'] == 'card' for success in successes.values()))

    def test_continue_failed_card_retains_successes_and_inspects_nested_artifacts(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import patch
        import graph_worker
        import pysas_ui as ui
        import ui_storage

        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        linked=Path(external.name).resolve()/'retry.sas';linked.write_text('%put broken;',encoding='utf-8')
        retry=fixtures.task('Retry');retry['rows']=[dict(id='linked',file=graph.read_sas(self.app,str(linked),link=True))]
        saved=self.group('Saved',nodes=[fixtures.task('Seed')])
        value=copy.deepcopy(self.value)
        value['nodes']=[self.group('G',[saved,retry,fixtures.task('After')],edges=[{'from':'Saved','to':'Retry'},{'from':'Retry','to':'After'}]),fixtures.task('Sibling')]
        value['edges']=[]
        folder,_,_=graph.prepare(self.app,value)
        def initial(_,source,destination,**options):
            if '%put broken;' in source.read_text(encoding='utf-8'):return self.output(destination,'SAS_ERROR','ERROR: old failure')
            result=self.output(destination);result.log+='NOTE: saved SAS output\n';return result
        self.assertEqual(self.run_graph(folder,initial)[0],1)
        group=folder/'tasks/task_G';relative=self.app.relative(group)
        self.assertEqual(self.app.details(relative)['graph_continue'],relative)
        original=self.result(folder);old_elapsed=self.result(group)['elapsed']
        # The nested branch can be terminal while its original sibling still runs.
        (folder/'graph-result.json').unlink()
        original_tasks={t['task_id']:dict(t,path=self.app.relative(folder/t['path'])) for t in original['tasks']}
        original_tasks['Sibling']['status']='RUNNING'
        self.app.commands['first']=dict(id='first',action='task-graph',graph_id=value['id'],name=value['name'],
            path=self.app.relative(folder),status='RUNNING',started=1,tasks=original_tasks)
        self.assertEqual(self.app.details(relative)['graph_continue'],relative)
        linked.write_text('%put fixed;',encoding='utf-8');calls=[]
        source_copies=[]
        def runner(_,source,destination,**options):
            code=source.read_text(encoding='utf-8');calls.append(code)
            result=self.output(destination);result.log+='NOTE: continued SAS output\n';return result
        class Process:
            stdin=None
            def poll(self):return 0
            def wait(self):return 0
        def popen(command,**options):
            source_copies.append(Path(command[3]))
            with patch.dict(os.environ,options['env']),patch('sys.stdout',new=io.StringIO()):
                self.assertEqual(graph_worker.execute(Path(command[3]),runner),0)
            return Process()
        platform=SimpleNamespace(name='nt',environ=os.environ,path=os.path)
        with patch('ui_launch.os',platform),patch('pysas_ui.os',platform),patch.object(ui.subprocess,'CREATE_NEW_PROCESS_GROUP',512,create=True),patch.object(ui.subprocess,'CREATE_NO_WINDOW',134217728,create=True),patch('pysas_ui.subprocess.Popen',side_effect=popen):
            result=self.app.launches.replay(dict(path=relative,mode='graph-continue'))
            self.assertTrue(result['command']['graph_card_scope'])
            self.assertEqual(result['command']['graph_preparing_paths'],[['G','Retry'],['G','After']])
            self.assertEqual(result['command']['elapsed_base'],old_elapsed)
            self.assertIn(folder,ui_storage.protected_runs(self.app))
            deadline=time.monotonic()+8
            while (self.app.launches.working() or self.app.processes) and time.monotonic()<deadline:time.sleep(.01)
            done=self.app.commands[result['id']]
            self.assertEqual(done['status'],'SUCCESS',done['message']);self.assertEqual(done['parts'],2)
            self.assertGreaterEqual(done['elapsed'],old_elapsed)
        self.assertEqual(len(calls),2)
        self.assertIn('%put fixed;',calls[0]);self.assertIn('%put task_After;',calls[1])
        continued=source_copies[0];result=self.result(continued)
        self.assertEqual(result['status'],'SUCCESS');self.assertEqual(result['parts'],2)
        self.assertEqual((continued/'task-graph.json').read_bytes(),(folder/'task-graph.json').read_bytes())
        log=(continued/'run.log').read_text(encoding='utf-8')
        for marker in ('Continuation, part 2','saved SAS output','continued SAS output','Refreshed linked SAS sources: retry.sas'):
            self.assertIn(marker,log)
        self.assertNotIn('ERROR: old failure',log)
        self.assertIn('ERROR: old failure',(group/'run.log').read_text(encoding='utf-8'))
        detail=self.app.details(self.app.relative(continued));self.assertFalse(detail['graph_continue'])
        saved_detail=self.app.details(next(t['path'] for t in detail['tasks'] if t['name']=='Saved'))
        leaf=self.app.details(saved_detail['tasks'][0]['path'])
        self.assertEqual(leaf['status'],'SUCCESS');self.assertEqual(leaf['export_scope'],'task')
        self.assertTrue(any(f['is_log'] for f in leaf['files']))

    def test_previous_flat_formats_upgrade_and_nested_authoring_binds_all_levels(self):
        old=copy.deepcopy(self.value);old['format']='pysas-task-graph-1';self.assertEqual(graph.validate_saved(old)['format'],graph.FORMAT)
        old_authoring=dict(format='pysas-task-graph-authoring-1',name='Old authored',egp=str(self.project),setup=[],nodes=[fixtures.task('A')],edges=[])
        self.assertEqual(graph.import_document(self.app,json.dumps(old_authoring).encode())['format'],graph.FORMAT)
        authored=dict(old_authoring,format=graph.AUTHORING_FORMAT,nodes=[self.group('G')]);imported=graph.import_document(self.app,json.dumps(authored).encode());self.assertEqual(imported['nodes'][0]['graph']['format'],graph.FORMAT)
        self.assertEqual(self.run_graph(graph.prepare(self.app,imported)[0],lambda p,s,d,**o:self.output(d))[0],0)

    def test_backup_preserves_nested_definitions_paths_and_replay_scope(self):
        import pysas_ui as ui
        value=copy.deepcopy(self.value);value['nodes']=[self.group('G')];value['edges']=[];fixtures.seed_legacy_saved_graph(self.app,value)
        folder,_,_=graph.prepare(self.app,value);self.run_graph(folder,lambda p,s,d,**o:self.output(d));key='nested_saved'
        spec=self.app.storage/'artifacts'/key/'launch/request.json';spec.parent.mkdir(parents=True);ui.atomic_json(spec,dict(action='task-graph',graph=value,graph_path=['G'],task_ids=['A']))
        item=dict(id=key,action='task-graph',graph_id=value['id'],graph_run_path=['G'],graph_task_ids=['A'],status='SUCCESS',started=1,name='Nested saved',args=[],tasks={},path=self.app.relative(folder),launch_request=self.app.relative(spec));self.app.commands[key]=item;self.app.save(item)
        archive,_=self.app.backup()
        with archive:raw=archive.read()
        self.app.backup(io.BytesIO(raw),len(raw));restored=next(c for c in self.app.commands.values() if c['id']!=key and c.get('launch_request'))
        request=json.loads(self.app.resolve(restored['launch_request']).read_text(encoding='utf-8'));self.assertEqual(request['graph_path'],['G']);self.assertEqual(request['task_ids'],['A']);self.assertEqual(request['graph']['nodes'][0]['kind'],'graph');self.assertEqual(request['graph']['id'],restored['graph_id']);self.assertNotEqual(restored['graph_id'],value['id'])
        detail=self.app.details(restored['path']);self.assertEqual(len(detail['tasks']),1);self.assertTrue(self.app.resolve(detail['tasks'][0]['path']).is_dir())

    def test_eight_levels_keep_physical_sas_paths_short_with_long_local_ids(self):
        value=copy.deepcopy(self.value);nodes=[fixtures.task('A')]
        for i in range(8):nodes=[self.group('Nested'+str(i)+'x'*40,nodes=nodes)]
        value['nodes']=nodes;value['edges']=[];folder,_,plan=graph.prepare(self.app,value)
        leaves=[t for t in plan['tasks'] if t['kind']=='task'];self.assertEqual(len(leaves),1)
        self.assertLess(len(leaves[0]['path']),100);self.assertEqual(len(leaves[0]['node_path']),9)
        self.assertEqual(self.run_graph(folder,lambda p,s,d,**o:self.output(d))[0],0)

    def test_failed_inner_branch_can_retry_while_another_branch_is_running(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import patch
        import graph_worker
        import pysas_ui as ui

        value=copy.deepcopy(self.value)
        value['nodes']=[self.group('G',nodes=[fixtures.task(k) for k in 'ABCD'],edges=[
            {'from':'A','to':'B'},{'from':'C','to':'D'},
        ])]
        value['edges']=[]
        sibling_entered=threading.Event()
        release_sibling=threading.Event()
        retried=[]
        output=self.output

        class SimulatedProcess:
            stdin=None

            def __init__(self,command,**options):
                self.rc=None
                self.thread=threading.Thread(target=self.execute,args=(Path(command[3]),Path(options['env']['PYSAS_UI_EVENTS'])),daemon=True)
                self.thread.start()

            def poll(self):
                return self.rc

            def wait(self):
                self.thread.join()
                return self.rc

            def execute(self,folder,event_path):
                manifest=json.loads((folder/'task-graph-plan.json').read_text(encoding='utf-8'))
                paths={(folder/task['path']).resolve():task['node_path'] for task in manifest['tasks']}
                mutex=threading.Lock()

                def emit(event,**payload):
                    with mutex,event_path.open('a',encoding='utf-8') as handle:
                        handle.write(json.dumps(dict(event=event,time=time.time(),**payload))+'\n')

                def runner(project,source,destination,**options):
                    card=paths[source.parent][-1]
                    if manifest['mode']=='graph':
                        if card=='A':return output(destination,'SAS_ERROR','ERROR: simulated failure')
                        if card=='C':
                            sibling_entered.set()
                            if not release_sibling.wait(10):raise TimeoutError('Test left the sibling branch waiting.')
                    else:retried.append(card)
                    return output(destination)

                try:
                    self.rc=graph_worker.execute(folder,runner,event_sink=emit)
                finally:
                    if self.rc is None:self.rc=1

        def wait_for(predicate):
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                if predicate():return
                time.sleep(.01)
            self.fail('Timed out waiting for the expected graph state.')

        def statuses(run_id):
            return {tuple(task.get('node_path',[])):task['status'] for task in self.app.commands[run_id]['tasks'].copy().values()}

        platform=SimpleNamespace(name='nt',environ=os.environ,path=os.path)
        with patch('ui_launch.os',platform),patch('pysas_ui.os',platform),patch.object(ui.subprocess,'CREATE_NEW_PROCESS_GROUP',512,create=True),patch.object(ui.subprocess,'CREATE_NO_WINDOW',134217728,create=True),patch('pysas_ui.subprocess.Popen',SimulatedProcess):
            original=self.app.launches.start(dict(action='task-graph',graph=value))
            original_id=original['id']
            self.assertEqual(original['command']['graph_preparing_paths'],[['G',key] for key in 'ABCD'])
            try:
                self.assertTrue(sibling_entered.wait(5))
                wait_for(lambda:statuses(original_id).get(('G','B'))=='BLOCKED_DEPENDENCY')
                self.assertEqual(statuses(original_id)[('G',)],'RUNNING')
                self.assertEqual(statuses(original_id)[('G','A')],'SAS_ERROR')
                for key in ['C','D']:
                    with self.assertRaisesRegex(ValueError,'already running, preparing, or queued'):
                        self.app.launches.start(dict(action='task-graph',graph=value,graph_path=['G'],task_id=key))
                retry=self.app.launches.start(dict(action='task-graph',graph=value,graph_path=['G'],task_ids=['A','B']))
                self.assertNotEqual(retry['id'],original_id)
                wait_for(lambda:self.app.commands[retry['id']]['status']=='SUCCESS')
                self.assertEqual(retried,['A','B'])
                self.assertEqual(self.app.commands[original_id]['status'],'RUNNING')
            finally:
                release_sibling.set()
                wait_for(lambda:not self.app.launches.working() and not self.app.processes)
