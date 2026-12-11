"""Task graph UI documents: portable drafts, validation and no execution side effects."""
from pathlib import Path
import copy
import io
import json
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import pysas_ui as ui
import ui_graph
import ui_stream
import ui_task_graph as graph


def project(path):
    with zipfile.ZipFile(path,'w') as z:
        z.writestr('project.xml','<ProjectCollection><Elements><Element Type="SAS.EG.ProjectElements.CodeTask"><Element><ID>A</ID><Label>Extract</Label></Element></Element></Elements></ProjectCollection>')
        z.writestr('A/code.sas','%put café;'.encode('cp1252'))
    return path


def source(key,code='%let ids=12;'):
    return dict(id='s_'+key,source_kind='inline',name=key,code=code,mode='whole')


def task(key,**values):
    return dict(id=key,name=key,rows=[source(key)],x=0,y=0,**values)


def document(**values):
    return dict(format=graph.FORMAT,id='example',name='Example',setup=[],nodes=[],edges=[],**values)


def seed_legacy_saved_graph(app, value):
    path=app.settings/'graphs'/(value['id']+'.json')
    path.parent.mkdir(parents=True,exist_ok=True)
    ui.atomic_json(path,graph.validate(value))


def legacy_portable(app, value):
    validated = graph.validate(value, require_checksums=True)
    return json.dumps(ui_stream.portable(validated, graph.assets(app, validated))).encode('utf-8')


class TaskGraphTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name).resolve();shutil.copy2(ROOT/'pysas.py',self.root/'pysas.py');self.app=ui.Workbench(self.root)
        self.project=project(self.root/'connection.egp');self.source=self.root/'program.sas';self.source.write_text('* (please do not delete) section_start: Extract;\n%put &ids.;\n* (please do not delete) section_end: Extract;',encoding='utf-8')
    def tearDown(self):self.app.stream_jobs.close();self.temp.cleanup()
    def populated(self):
        value=document();value['egp']=ui_stream.describe(self.app,self.project);value['setup']=[task('Libraries'),task('Parameters')];value['setup'][0]['rows'][0]['code']='libname vdi "server-path";'
        first=task('Extract');first['rows'].append(dict(id='sas',source_kind='file',file=ui_stream.describe(self.app,self.source),mode='section',sections=['Extract']))
        value['nodes']=[first,task('Report')];value['nodes'][1].update(x=410,y=85,export_tables=True,consolidate_tables=True)
        value['edges']=[{'from':'Extract','to':'Report'}];value['viewport']=dict(x=-300,y=95,zoom=.75)
        return value

    def test_blank_draft_is_saveable_but_dependencies_are_strict_and_setup_has_no_edges(self):
        value=document();value['nodes']=[dict(id='A',name='A',rows=[dict(id='empty',source_kind='file')],x=-30,y=10),task('B')]
        validated=graph.validate(value);self.assertEqual(validated['workers'],10);self.assertIsNone(validated['nodes'][0]['rows'][0]['file'])
        saved=json.dumps(validated).encode();self.assertEqual(graph.import_document(self.app,saved)['nodes'][0]['x'],-30)
        value['setup']=[task('Setup')]
        for edges in ([{'from':'A','to':'B'},{'from':'B','to':'A'}],[{'from':'Setup','to':'A'}],[{'from':'A','to':'A'}],[{'from':'A','to':'Missing'}],[{'from':'A','to':'B'}]*2):
            with self.assertRaises(ValueError):graph.validate({**value,'edges':edges})
        for replacement in ({'workers':0},{'viewport':{'zoom':0}},{'viewport':{'x':float('nan')}}):
            with self.assertRaises(ValueError):graph.validate({**value,**replacement})
        duplicate=copy.deepcopy(value);duplicate['nodes'][1]['rows'][0]['id']='empty'
        with self.assertRaisesRegex(ValueError,'unique'):graph.validate(duplicate)

    def test_graph_file_saves_paths_and_active_inline_code_without_running_sas(self):
        value=self.populated()
        value['nodes'][0]['rows'][1]['code']='%put inactive;'
        with patch.object(self.app,'launch',side_effect=AssertionError('Editor must not execute')),patch('engine.run_sas',side_effect=AssertionError('Editor must not execute')):
            saved=graph.file_definition(value)
            self.assertEqual(saved['format'],graph.FILE_FORMAT)
            self.assertEqual(saved['egp'],dict(path=str(self.project),name=self.project.name))
            self.assertEqual(saved['nodes'][0]['rows'][1]['file'],dict(path=str(self.source),name=self.source.name))
            self.assertNotIn('code',saved['nodes'][0]['rows'][1]);self.assertNotIn('assets',saved)
            self.assertEqual(saved['nodes'][0]['rows'][0]['code'],'%let ids=12;')
            loaded=graph.import_document(self.app,json.dumps(saved).encode())
        self.assertEqual(loaded['viewport'],value['viewport']);self.assertEqual(loaded['nodes'][0]['rows'][1]['file']['sections'],['Extract'])
        self.assertEqual(loaded['id'],value['id'])
        self.assertFalse((self.app.settings/'graphs').is_dir());self.assertFalse((self.app.storage/'artifacts').is_dir())

    def test_portable_json_restores_sources_setup_order_outputs_and_view_on_another_pc(self):
        value=self.populated();value['shared_work']=dict(enabled=True,path='/server/shared',libref='VDI')
        raw=legacy_portable(self.app,value);self.source.unlink();self.project.unlink()
        second=self.root/'second';second.mkdir();shutil.copy2(ROOT/'pysas.py',second/'pysas.py');app=ui.Workbench(second)
        try:
            restored=graph.import_document(app,raw)
            self.assertEqual(restored['id'],value['id']);self.assertEqual(restored['edges'],value['edges']);self.assertEqual(restored['viewport'],value['viewport']);self.assertEqual([n['name'] for n in restored['setup']],['Libraries','Parameters']);self.assertTrue(restored['nodes'][1]['consolidate_tables'])
            compiled=ui_stream.compose(app,dict(restored,format=ui_stream.FORMAT,rows=[*graph.all_rows({**restored,'nodes':[]}),*restored['nodes'][0]['rows']]))['source']
            self.assertLess(compiled.index('libname vdi'),compiled.index('%put &ids.;'));self.assertIn('options user=VDI;',compiled)
            self.assertEqual(restored['nodes'][0]['rows'][1]['file']['sections'],['Extract'])
        finally:app.stream_jobs.close()

    def test_tampered_or_cyclic_import_is_atomic(self):
        value=json.loads(legacy_portable(self.app,self.populated()));value['assets'][next(iter(value['assets']))]='AAAA'
        before=list((self.app.tasks/'stream-sources').glob('*')) if (self.app.tasks/'stream-sources').exists() else []
        with self.assertRaises(ValueError):graph.import_document(self.app,json.dumps(value).encode())
        after=list((self.app.tasks/'stream-sources').glob('*')) if (self.app.tasks/'stream-sources').exists() else []
        self.assertEqual(before,after)
        value['edges'].append({'from':'Report','to':'Extract'})
        with self.assertRaisesRegex(ValueError,'Circular'):graph.import_document(self.app,json.dumps(value).encode())

    def test_graph_reopens_changed_linked_sources_and_reports_missing_files_locally(self):
        value=self.populated()
        selected=dict(id='p_A',program_id='A',name='Extract',flow='Unassigned')
        value['nodes'][0]['rows'].append(dict(id='project_A',source_kind='egp',project=ui_stream.describe(self.app,self.project),programs=[selected]))
        saved=graph.file_definition(value)
        self.assertEqual(saved['nodes'][0]['rows'][-1]['programs'][0]['program_id'],'A')
        self.assertNotIn('file',saved['nodes'][0]['rows'][-1]['programs'][0])
        self.source.write_text('%put old;\n* (please do not delete) section_start: New;\n%put current;\n* (please do not delete) section_end: New;\n',encoding='utf-8')
        current_project=self.root/'latest.egp'
        with zipfile.ZipFile(self.project) as original, zipfile.ZipFile(current_project,'w') as new:
            new.writestr('project.xml',original.read('project.xml'));new.writestr('A/code.sas','%put current_egp;')
        current_project.replace(self.project)
        for definition in (saved,value):  # V3 paths and V2 checksums from earlier previews
            loaded=graph.import_document(self.app,json.dumps(definition).encode())
            rows=loaded['nodes'][0]['rows']
            self.assertEqual(rows[1]['file']['sections'],['New']);self.assertEqual(rows[1]['sections'],['Extract'])
            self.assertEqual(ui_stream.read_asset(self.app,rows[2]['programs'][0]['file'],'.sas'),b'%put current_egp;')
        rows[1]['sections']=['New'];rows[1]['section']=''
        self.source.write_text(self.source.read_text(encoding='utf-8').replace('%put current;', '%put changed_after_open;'),encoding='utf-8')
        folder,_,_=graph.prepare(self.app,loaded,task_id='Extract')
        submitted=(folder/'tasks/task_Extract/source.sas').read_text(encoding='utf-8')
        self.assertIn('%put changed_after_open;',submitted);self.assertIn('%put current_egp;',submitted)
        self.assertNotIn('assets',json.loads((folder/'task-graph.json').read_text(encoding='utf-8')))
        self.source.unlink()
        reopened=graph.import_document(self.app,json.dumps(saved).encode())
        self.assertTrue(reopened['nodes'][0]['rows'][1]['file']['source_error'])
        self.assertEqual(reopened['nodes'][1]['rows'][0]['analysis']['lines'],1)

    def test_authoring_json_reopens_with_the_same_identity(self):
        authored=dict(format=graph.AUTHORING_FORMAT,name='Monthly',nodes=[task('Report')],setup=[],edges=[])
        opened=graph.import_document(self.app,json.dumps(authored).encode())
        again=graph.import_document(self.app,json.dumps(authored,indent=2).encode())
        self.assertEqual(opened['id'],again['id'])
        authored['id']='monthly';self.assertEqual(graph.import_document(self.app,json.dumps(authored).encode())['id'],'monthly')

    def test_external_sas_path_is_used_for_refresh_and_each_new_submission(self):
        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        source = Path(external.name).resolve() / 'Monthly code.sas'
        source.write_bytes(self.source.read_bytes())
        value = self.populated()
        row = value['nodes'][0]['rows'][1]
        row['file'] = graph.read_sas(self.app, str(source), link=True)
        definition = graph.file_definition(value)
        self.assertEqual(definition['nodes'][0]['rows'][1]['file']['path'], str(source))
        self.assertNotIn('assets', definition)
        portable = legacy_portable(self.app, value)

        source.write_text(self.source.read_text(encoding='utf-8').replace('%put &ids.;', '%put second;')
                          + '\n* (please do not delete) section_start: New;\n%put new;\n* (please do not delete) section_end: New;',
                          encoding='utf-8')
        for draft in (graph.refresh(self.app, value), graph.import_document(self.app, portable)):
            ref = draft['nodes'][0]['rows'][1]['file']
            self.assertEqual(ref['origin_path'], str(source))
            self.assertEqual(ref['sections'], ['Extract', 'New'])

        for version, options in [('third', {}), ('fourth', {'task_id': 'Extract'})]:
            source.write_text(f'* (please do not delete) section_start: Extract;\n%put {version};\n* (please do not delete) section_end: Extract;',
                              encoding='utf-8')
            folder, _, _ = graph.prepare(self.app, value, **options)
            code = (folder / 'tasks/task_Extract/source.sas').read_text(encoding='utf-8')
            self.assertIn(f'%put {version};', code)
        source.write_text('%put section_removed;', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, "section 'Extract'"):
            graph.prepare(self.app, value, task_id='Extract')
        source.unlink()
        missing = graph.refresh(self.app, definition)['nodes'][0]['rows'][1]['file']
        self.assertIn(str(source), missing['source_error'])
        with self.assertRaises(ValueError) as error:
            graph.prepare(self.app, value, task_id='Extract')
        self.assertIn(str(source), str(error.exception))

    def test_saved_data_roundtrip_remaps_new_graph_refs_and_preserves_existing_graphs(self):
        upload=self.app.upload({'target':['stream'],'name':['source.sas']},io.BytesIO(b'%put restored;'),14)
        value=document();value['nodes']=[dict(id='A',name='A',x=0,y=0,rows=[dict(id='r',file=upload)])];seed_legacy_saved_graph(self.app,value)
        archive,_=self.app.backup()
        with archive:raw=archive.read()
        result=self.app.backup(io.BytesIO(raw),len(raw));self.assertEqual(result['graphs'],1)
        copies=list((self.app.settings/'graphs').glob('*.json'));self.assertEqual(len(copies),2);other=next(path for path in copies if path.stem!='example');restored=graph.import_document(self.app,other.read_bytes());ref=restored['nodes'][0]['rows'][0]['file']
        self.assertNotEqual(ref['path'],upload['path']);self.assertEqual(self.app.resolve(ref['path']).read_bytes(),b'%put restored;')

    def test_saved_graph_larger_than_old_two_mb_limit_survives_config_backup(self):
        value=document();value['nodes']=[dict(id='A',name='A',x=0,y=0,rows=[source(str(i),'%put x;\n'*90000) for i in range(3)])]
        seed_legacy_saved_graph(self.app,value);archive,_=self.app.backup(configs_only=True)
        with archive:raw=archive.read()
        self.assertEqual(self.app.backup(io.BytesIO(raw),len(raw))['graphs'],1)

    def test_legacy_graph_opens_as_a_new_draft_without_overwriting_legacy_or_executing(self):
        legacy=dict(format='pysas-graph-1',id='old',name='Old graph',workers=10,connection=str(self.project),setup=[],nodes=[dict(id='A',name='Extract',source=dict(type='egp',path=str(self.project),program_id='A'),x=50,y=60)],edges=[])
        old=ui_graph.save(self.app,{'graph':legacy});loaded=graph.import_document(self.app,self.app.resolve(old['path']).read_bytes());self.assertNotEqual(loaded['id'],'old')
        self.assertEqual(loaded['nodes'][0]['rows'][0]['source_kind'],'egp');self.assertEqual(loaded['nodes'][0]['rows'][0]['programs'][0]['file']['has_code'],True)
        self.assertEqual(ui_graph.load(self.app,'old')['revision'],old['revision'])


if __name__=='__main__':unittest.main()
