"""Activation/recovery contracts at real filesystem, subprocess, SQLite and HTTP boundaries."""
from __future__ import annotations

import copy
from contextlib import contextmanager, redirect_stdout
import io
import json
import os
from pathlib import Path
import socket
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.request

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import cli
from catalog import Catalog, canonical_bytes, load_pack
from configuration import (ConfigurationError, ConfigurationStore, compatibility_diff,
                           default_config_path, digest, fallback, prepare, selected_export)
from evidence import EvidenceResolver
from test_monitor import Fixture, SECRET


def example():
    return load_pack(APP / 'tests/packs/accepted/worked-graph.json').pack


def settings(folder, *, source='lab'):
    return {'selectedSource': source, 'sources': {source: {'bindings': {'rootDefault': 'field-lab/delivery', 'childDefault': 'field-lab/investigation'},
            'userdata': str(folder), 'database': str(folder / 'statev2.sqlite')}},
            'projects': [{'sourceId': source, 'projectId': 'p1', 'bindings': {'rootDefault': None}}]}


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='configuration-test-')
        self.folder = Path(self.temp.name)
        self.store = ConfigurationStore(self.folder / 'private/config.json')
        self.env = dict(os.environ, XDG_CONFIG_HOME=str(self.folder / 'xdg'), PYTHONDONTWRITEBYTECODE='1')
        self.env_patch = patch.dict(os.environ, self.env)
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        self.temp.cleanup()

    def run_cli(self, *args, expected=0, config=True):
        command = [sys.executable, '-B', str(APP / 'cli.py')]
        if config:
            command.extend(['--config', str(self.store.path)])
        result = subprocess.run([*command, *map(str, args)], env=self.env, capture_output=True, text=True, timeout=35)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        return result

    def activate(self, pack=None, **kwargs):
        with self.store.lock():
            old = self.store.load(allow_missing=True)
            effective, snapshots, registry, warnings = prepare(old, [pack or example()], **kwargs)
            result = self.store.publish(old, effective, snapshots, registry)
        return result

    def test_fresh_cli_without_app_edits_and_idempotent_repeat(self):
        before = (APP / 'monitor.py').read_bytes()
        draft = self.folder / 'draft.json'; draft.write_bytes(canonical_bytes(example()))
        self.run_cli('validate', '--pack', draft)
        self.assertFalse(self.store.path.exists())
        first = json.loads(self.run_cli('configure', '--pack', draft).stdout)
        second = json.loads(self.run_cli('configure', '--pack', draft).stdout)
        self.assertTrue(first['changed']); self.assertFalse(second['changed'])
        self.assertEqual(first['generation'], second['generation'])
        loaded = self.store.load()
        self.assertEqual(loaded.catalog.active_versions, {'field-lab': '2.1.0', 'firstpick': '1.0.0'})
        self.assertEqual((APP / 'monitor.py').read_bytes(), before)
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.root.stat().st_mode & 0o777, 0o700)
        self.assertEqual(Path(first['instructions']).read_bytes(), loaded.instructions)
        text = loaded.instructions.decode()
        for promise in ('full relevant structured plan', 'one entry per node', 'including retries', 'every child brief', 'advisory', 'may be unknown'):
            self.assertIn(promise, text)
        self.assertIn('[workflow:field-lab/delivery/prototype]', text)
        self.assertNotIn(str(self.folder), text)

    def test_cli_instruction_path_belongs_to_reported_generation_after_another_writer(self):
        for operation in ('configure', 'no-op', 'rollback'):
            with self.subTest(operation=operation):
                self.store = ConfigurationStore(self.folder / operation / 'config.json')
                if operation != 'configure':
                    self.activate()
                if operation == 'rollback':
                    newer = example(); newer['version'] = '2.1.1'
                    self.activate(newer)
                draft = self.folder / 'draft.json'
                draft.write_bytes(canonical_bytes(example()))
                arguments = ['--config', str(self.store.path), 'configure']
                if operation == 'configure':
                    arguments.extend(['--pack', str(draft)])
                elif operation == 'rollback':
                    arguments.append('--rollback')
                original_lock = ConfigurationStore.lock

                @contextmanager
                def second_writer_after_unlock(store):
                    with original_lock(store):
                        yield
                    # A legal second publication occurs before CLI response assembly.
                    with original_lock(store):
                        old = store.load()
                        newer = example(); newer['version'] = '2.1.2'
                        effective, snapshots, registry, _ = prepare(old, [newer])
                        store.publish(old, effective, snapshots, registry)

                output = io.StringIO()
                with patch.object(ConfigurationStore, 'lock', second_writer_after_unlock), redirect_stdout(output):
                    self.assertEqual(cli.main(arguments), 0)
                report = json.loads(output.getvalue())
                generation = json.loads(self.store.artifact('generations', report['generation']).read_bytes())
                self.assertNotEqual(self.store.load().generation, report['generation'])
                expected = self.store.artifact('instructions', generation['instructions'])
                self.assertEqual(Path(report['instructions']), expected)
                self.assertEqual(digest(expected.read_bytes()), generation['instructions'])

    def test_first_activation_can_rollback_to_bundled_effective_state(self):
        self.activate()
        self.store.rollback()
        restored = self.store.load()
        self.assertEqual(restored.catalog.active_versions, {'firstpick': '1.0.0'})
        self.assertIn('field-lab@2.1.0', restored.registry)
        self.assertEqual(len(restored.catalog.packs), 1)

    def test_registry_survives_restart_rollback_and_disable(self):
        self.activate()
        updated = example(); updated['version'] = '2.1.1'; updated['title'] = 'Updated words'
        self.activate(updated)
        self.store.rollback()
        loaded = ConfigurationStore(self.store.path).load()
        self.assertEqual(loaded.catalog.active_versions['field-lab'], '2.1.0')
        updated['title'] = 'Reuse a registered identity with other bytes'
        with self.assertRaisesRegex(ConfigurationError, 'same version'):
            prepare(loaded, [updated])
        with self.store.lock():
            old = self.store.load(); effective, snapshots, registry, _ = prepare(old, disable=['field-lab@2.1.0'])
            self.store.publish(old, effective, snapshots, registry)
        self.assertIn('field-lab@2.1.0', self.store.load().registry)
        changed = example(); changed['title'] = 'Modified'
        draft = self.folder / 'reuse.json'; draft.write_bytes(canonical_bytes(changed))
        self.run_cli('configure', '--pack', draft, expected=1)
        self.assertIn('field-lab@2.1.1', self.store.load().registry)

    def test_normalized_whitespace_does_not_create_a_new_version(self):
        self.activate()
        draft = self.folder / 'pretty.json'; draft.write_text(json.dumps(example(), indent=4))
        report = json.loads(self.run_cli('configure', '--pack', draft).stdout)
        self.assertFalse(report['changed'])

    def test_exact_pin_and_active_version_are_distinct(self):
        self.activate()
        newer = example(); newer['version'] = '2.1.1'
        self.activate(newer)
        loaded = self.store.load(); resolver = EvidenceResolver(loaded.catalog)
        def target(text):
            return resolver.resolve('lab', 'p1', 'root', 'inspected', [{'rawText': text, 'status': 'running'}])['workflow']['resolvedRef']
        self.assertEqual(target('[workflow:field-lab/delivery/prototype]'), 'field-lab@2.1.1/delivery')
        self.assertEqual(target('[workflow:field-lab@2.1.0/delivery/prototype]'), 'field-lab@2.1.0/delivery')
        self.assertIsNone(target('[workflow:field-lab@9.0.0/delivery/prototype]'))
        older = example(); older['version'] = '1.0.0'
        with self.store.lock():
            old = self.store.load(); effective, snapshots, registry, _ = prepare(old, pins=[older]); self.store.publish(old, effective, snapshots, registry)
        self.assertEqual(self.store.load().catalog.active_versions['field-lab'], '2.1.1')

    def test_project_source_null_precedence_and_suggestions_are_explicit(self):
        self.activate(settings=settings(self.folder))
        loaded = self.store.load()
        resolver = EvidenceResolver(loaded.catalog, source_bindings=loaded.source_bindings, project_bindings=loaded.project_bindings)
        def ref(source, project, lineage='root'):
            return resolver.resolve(source, project, lineage, 'absent', [])['workflow']['resolvedRef']
        self.assertIsNone(ref('lab', 'p1'))
        self.assertEqual(ref('lab', 'p1', 'subagent'), 'field-lab@2.1.0/investigation')
        self.assertEqual(ref('lab', 'p2'), 'field-lab@2.1.0/delivery')
        self.assertEqual(ref('elsewhere', 'p1'), 'firstpick@1.0.0/main')
        explicit = resolver.resolve('lab', 'p1', 'root', 'inspected', [{'rawText': '[workflow:field-lab/delivery/docs]', 'status': 'running'}])
        self.assertEqual(explicit['workflow']['resolution'], 'explicit-marker')
        bad = settings(self.folder, source='lab:thread:b')
        with self.assertRaises(ValueError): prepare(loaded, settings=bad)
        self.assertNotIn('suggestedBindings', loaded.effective)
        minimal = load_pack(APP / 'examples/minimal/pack.json').pack
        effective, snapshots, _, _ = prepare(loaded, [minimal])
        self.assertEqual(effective['sources']['lab']['bindings']['rootDefault'], 'field-lab/delivery')
        effective, snapshots, _, _ = prepare(loaded, [minimal], suggestions='lab-notes')
        self.assertEqual(effective['sources']['lab']['bindings']['rootDefault'], 'lab-notes/publish-note')

    def test_major_version_required_for_removed_ids_and_changed_nodes_are_disclosed(self):
        old = Catalog([example()], {'field-lab': '2.1.0'})
        draft = example(); draft['version'] = '2.2.0'
        draft['workflows'] = [w for w in draft['workflows'] if w['id'] != 'investigation']
        for w in draft['workflows']:
            w.pop('references', None)
            for node in w['nodes']: node.pop('delegation', None)
        draft.pop('suggestedBindings', None)
        with self.assertRaisesRegex(ConfigurationError, 'higher major'):
            compatibility_diff(old, Catalog([draft], {'field-lab': '2.2.0'}))
        draft['version'] = '3.0.0'
        warnings = compatibility_diff(old, Catalog([draft], {'field-lab': '3.0.0'}))
        self.assertIn('migration-required:field-lab/investigation', warnings)
        updated = example(); updated['version'] = '2.1.1'; updated['workflows'][0]['nodes'][0]['label'] = 'New wording'
        self.assertIn('review-node-meaning:field-lab/delivery/triage', compatibility_diff(old, Catalog([updated], {'field-lab': '2.1.1'})))

    def test_interruption_before_and_after_publish_preserves_complete_generation(self):
        self.activate()
        original = self.store.path.read_bytes()
        # Actual process death, with no Python cleanup, at each publication seam.
        script = '''import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from configuration import ConfigurationStore,prepare
from catalog import load_pack
s=ConfigurationStore(sys.argv[2])
with s.lock():
 old=s.load(); p=load_pack(Path(sys.argv[1])/'tests/packs/accepted/worked-graph.json').pack;p['version']=sys.argv[4]
 effective,snapshots,registry,_=prepare(old,[p])
 s.publish(old,effective,snapshots,registry,checkpoint=lambda phase: os._exit(73) if phase==sys.argv[3] else None)
'''
        for phase, version in [('before-publish', '2.1.1'), ('after-publish', '2.1.2')]:
            result = subprocess.run([sys.executable, '-B', '-c', script, str(APP), str(self.store.path), phase, version], env=self.env, timeout=15)
            self.assertEqual(result.returncode, 73)
            loaded = ConfigurationStore(self.store.path).load()
            if phase == 'before-publish':
                self.assertEqual(self.store.path.read_bytes(), original)
                self.assertEqual(loaded.catalog.active_versions['field-lab'], '2.1.0')
            else:
                self.assertEqual(loaded.catalog.active_versions['field-lab'], version)
                self.store.rollback()
                self.assertEqual(self.store.load().catalog.active_versions['field-lab'], '2.1.0')

    def test_failed_atomic_writes_leave_old_or_new_complete_generation(self):
        for fail_after in (1,2,3,4):
            with self.subTest(fail_after=fail_after):
                store=ConfigurationStore(self.folder/f'write-{fail_after}'/'config.json')
                with store.lock():
                    initial=store.load(allow_missing=True);e,s,r,_=prepare(initial,[example()]);store.publish(initial,e,s,r)
                    old=store.load();pointer=store.path.read_bytes()
                    newer=example();newer['version']='2.1.1';e,s,r,_=prepare(old,[newer])
                    original=store._atomic;writes=[]
                    def fail(path,raw):
                        original(path,raw);writes.append(path)
                        if len(writes)==fail_after: raise OSError('injected write failure')
                    with patch.object(store,'_atomic',side_effect=fail):
                        with self.assertRaises(OSError): store.publish(old,e,s,r)
                loaded=ConfigurationStore(store.path).load()
                self.assertEqual(loaded.catalog.active_versions['field-lab'],'2.1.1' if fail_after==4 else '2.1.0')
                if fail_after<4: self.assertEqual(store.path.read_bytes(),pointer)

    def test_concurrent_writer_is_rejected_without_pointer_change(self):
        self.activate(); original = self.store.path.read_bytes()
        with self.store.lock():
            result = self.run_cli('configure', expected=1)
            self.assertIn('directory lock', result.stderr)
        self.assertEqual(self.store.path.read_bytes(), original)
        self.run_cli('configure')

    def test_corrupt_snapshots_instructions_registry_and_previous_fail_closed(self):
        for target in ('snapshot', 'instructions', 'registry', 'previous'):
            with self.subTest(target=target):
                store = ConfigurationStore(self.folder / target / 'config.json')
                with store.lock():
                    old = store.load(allow_missing=True); e,s,r,_=prepare(old,[example()]); store.publish(old,e,s,r)
                loaded = store.load(); pointer = store.path.read_bytes()
                if target == 'snapshot':
                    path = store.artifact('snapshots', loaded.registry['field-lab@2.1.0']); path.write_bytes(b'corrupt')
                elif target == 'instructions':
                    generation = json.loads(store.artifact('generations', loaded.generation).read_bytes())
                    store.artifact('instructions', generation['instructions']).write_bytes(b'corrupt')
                elif target == 'previous':
                    store.artifact('generations', loaded.previous).write_bytes(b'corrupt')
                else:
                    path = store.artifact('generations', loaded.generation)
                    value = json.loads(path.read_bytes()); value['registry']['firstpick@1.0.0'] = loaded.registry['field-lab@2.1.0']
                    raw = canonical_bytes(value); store.artifact('generations',digest(raw)).write_bytes(raw)
                    store.path.write_bytes(canonical_bytes({'schemaVersion':1,'generation':digest(raw)}))
                with self.assertRaises((ValueError,OSError)): store.load()
                with self.assertRaises((ValueError,OSError)): store.rollback()
                if target != 'registry': self.assertEqual(store.path.read_bytes(), pointer)

    def test_existing_orphan_content_addressed_corruption_is_never_overwritten(self):
        self.activate(); loaded = self.store.load(); pointer = self.store.path.read_bytes()
        newer = example(); newer['version'] = '2.1.1'; content = digest(canonical_bytes(newer))
        path = self.store.artifact('snapshots', content); path.write_bytes(b'wrong')
        with self.store.lock():
            e,s,r,_ = prepare(loaded,[newer])
            with self.assertRaisesRegex(ConfigurationError, 'corrupt'):
                self.store.publish(loaded,e,s,r)
        self.assertEqual(path.read_bytes(),b'wrong'); self.assertEqual(self.store.path.read_bytes(),pointer)

    def test_corrupt_default_and_explicit_missing_fail_instead_of_fallback(self):
        default = default_config_path(); default.parent.mkdir(parents=True); default.write_text('{}')
        self.run_cli('validate', config=False, expected=1)
        self.run_cli('validate', expected=1)
        self.assertFalse(self.store.path.exists())
        self.activate()
        self.run_cli('validate')  # explicit config wins over corrupt default

    def test_unsupported_schema_duplicate_keys_and_invalid_settings_fail_without_writes(self):
        for raw in ('{"schemaVersion":2,"generation":"'+'0'*64+'"}', '{"schemaVersion":1,"schemaVersion":1}', '[]', 'NaN'):
            self.store.path.parent.mkdir(parents=True, exist_ok=True); self.store.path.write_text(raw)
            self.run_cli('configure', expected=1)
            self.assertEqual(self.store.path.read_text(), raw)
        self.store.path.unlink()
        for invalid in ({}, {'selectedSource':'bad:source','sources':{},'projects':[]}, {'selectedSource':'lab','sources':{'lab':{'bindings':{},'database':'relative'}},'projects':[]}):
            with self.assertRaises(ValueError): prepare(fallback(),settings=invalid)
        self.assertFalse(self.store.path.exists())

    def test_live_embedded_reference_size_and_catalog_overflow_do_not_activate(self):
        self.activate(); pointer=self.store.path.read_bytes(); original_files=set(self.store.root.rglob('*'))
        pack={'schemaVersion':1,'id':'huge','version':'1.0.0','title':'Size boundary','workflows':[{'id':'flow','title':'Flow','entryNode':'n','starterBrief':'Start','guides':{},'nodes':[{'id':'n','kind':'step','label':'N'}],'edges':[]}]}
        guides=pack['workflows'][0]['guides']
        for i in range(40):
            guides[f'g{i}']={'title':'G','takeaway':'T','checks':[],'output':'O','prompt':'<'*15000}
        # Individually under 1 MiB and a reference page under 6 MiB, but its
        # live assembly embeds that escaped pristine page and exceeds 6 MiB.
        from assemble import assemble_page
        standalone=Catalog([pack],{'huge':'1.0.0'})
        self.assertLess(len(assemble_page(standalone,'huge/flow')),6*1024*1024)
        with self.assertRaisesRegex(ValueError,'assembled page'):
            prepare(self.store.load(),[pack])
        copies=[]
        for i in range(6):
            other=copy.deepcopy(pack);other['id']=f'huge-{i}';copies.append(other)
        with self.assertRaisesRegex(ValueError,'3 MiB'):
            Catalog(copies,{p['id']:'1.0.0' for p in copies})
        self.assertEqual(self.store.path.read_bytes(),pointer);self.assertEqual(set(self.store.root.rglob('*')),original_files)

    def test_portable_validation_export_does_not_import_writer_lock(self):
        # Simulate a platform without fcntl, retaining normal Python I/O.
        with patch.dict(sys.modules, {'fcntl':None}):
            loaded=fallback()
            exported=selected_export(loaded.catalog,['firstpick@1.0.0'])
            from assemble import export_reference
            export_reference(exported,'firstpick/main',self.folder/'portable.html')
            with self.assertRaisesRegex(ConfigurationError,'POSIX flock'):
                with self.store.lock(): pass
        self.assertTrue((self.folder/'portable.html').exists())

    def test_configured_export_selects_only_public_packs_no_private_state(self):
        self.activate(settings=settings(self.folder))
        output=self.folder/'public.html'
        report=json.loads(self.run_cli('export','--select','field-lab@2.1.0','--workflow','field-lab/delivery','--output',output).stdout)
        self.assertEqual(report['packs'],['field-lab@2.1.0'])
        page=output.read_text()
        for private in (str(self.folder),'statev2.sqlite','selectedSource','"sources"','"projects"',SECRET,'PRIVATE WALLPAPER','firstpick@1.0.0'):
            self.assertNotIn(private,page)
        self.assertIn("connect-src &#x27;none&#x27;",page)
        self.assertIn('triage',page)
        self.run_cli('export','--workflow','field-lab/delivery','--output',self.folder/'unselected.html',expected=1)
        self.assertFalse((self.folder/'unselected.html').exists())

    def test_public_draft_export_never_reads_corrupt_private_config_and_warns_by_ids(self):
        pack=example();pack['workflows'][0].setdefault('references',[]).append({'id':'private-link','kind':'external','label':'Private','url':'https://127.0.0.1/private/path'})
        draft=self.folder/'draft.json';draft.write_bytes(canonical_bytes(pack))
        self.store.path.parent.mkdir(parents=True);self.store.path.write_text('broken private config')
        result=self.run_cli('export','--pack',draft,'--workflow','field-lab/delivery','--output',self.folder/'export.html')
        self.assertIn('private-reference:delivery/private-link',result.stdout)
        self.assertNotIn('127.0.0.1',result.stdout)
        self.assertNotIn('private/path',result.stdout)

    def test_missing_external_target_is_named_without_paths_or_untrusted_prose(self):
        pack=example()
        pack['workflows'][0].setdefault('references',[]).append({'id':'missing','kind':'workflow','label':'PRIVATE LABEL','packId':'not-installed','workflowId':'review'})
        draft=self.folder/'draft.json';draft.write_bytes(canonical_bytes(pack))
        result=self.run_cli('validate','--pack',draft,expected=1)
        self.assertIn('missing-target',result.stderr)
        self.assertIn('not-installed/review',result.stderr)
        self.assertNotIn('PRIVATE LABEL',result.stderr)
        self.assertNotIn(str(self.folder),result.stderr)
        self.assertFalse(self.store.path.exists())

    def test_nonregular_drafts_and_corrupt_monitor_startup_fail_promptly(self):
        fifo=self.folder/'input.fifo';os.mkfifo(fifo)
        self.run_cli('validate','--pack',fifo,expected=1)
        self.assertFalse(self.store.path.exists())
        self.store.path.parent.mkdir(parents=True);self.store.path.write_text('{}')
        result=subprocess.run([sys.executable,'-B',str(APP/'monitor.py'),'--config',str(self.store.path),'--userdata',str(self.folder),'--port','0'],env=self.env,capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,1)
        self.assertIn('cannot load configuration',result.stderr)
        self.assertFalse((self.folder/'statev2.sqlite').exists())

    def test_source_selection_and_explicit_path_precedence_are_shared(self):
        from configuration import source_paths
        self.activate(settings=settings(self.folder))
        loaded=self.store.load()
        self.assertEqual(source_paths(loaded,default_userdata=Path('/fallback')),('lab',self.folder/'statev2.sqlite',self.folder))
        self.assertEqual(source_paths(loaded,userdata=Path('/explicit'),default_userdata=Path('/fallback')),('lab',Path('/explicit/statev2.sqlite'),Path('/explicit')))
        self.assertEqual(source_paths(loaded,database=Path('/chosen.sqlite'),userdata=Path('/explicit'),default_userdata=Path('/fallback')),('lab',Path('/chosen.sqlite'),Path('/explicit')))
        for invalid in ('','lab:thread:b','unregistered'):
            with self.assertRaises(ValueError): source_paths(loaded,invalid,default_userdata=Path('/fallback'))

    def test_export_closes_typed_targets_without_inert_suggested_pack(self):
        from configuration import reference_catalog
        root=example()
        target=load_pack(APP/'examples/minimal/pack.json').pack
        hints=copy.deepcopy(target);hints['id']='private-hints'
        root['workflows'][0].setdefault('references',[]).append({'id':'public-note','kind':'workflow','label':'Note','packId':'lab-notes','workflowId':'publish-note'})
        root['suggestedBindings']={'rootDefault':'private-hints/publish-note'}
        catalog=Catalog([root,target,hints],{'field-lab':'2.1.0','lab-notes':'1.0.0','private-hints':'1.0.0'})
        shared=selected_export(catalog,['field-lab@2.1.0'])
        self.assertEqual({p['id'] for p in shared.packs},{'field-lab','lab-notes'})
        self.assertTrue(all('suggestedBindings' not in p for p in shared.packs))
        self.assertNotIn(b'private-hints',canonical_bytes(shared.packs))
        self.assertEqual(shared.require_workflow('lab-notes/publish-note')['entryNode'],'draft')
        # Draft export can omit the unrelated hints pack for the same reason.
        self.assertEqual(len(reference_catalog([root,target],{'field-lab':'2.1.0','lab-notes':'1.0.0'}).packs),2)

    def test_pinning_cannot_bypass_forward_node_removal_check(self):
        draft = self.folder / 'breaking-patch.json'
        pack = load_pack(APP / 'examples/minimal/pack.json').pack
        pack['version'] = '1.0.1'
        workflow = pack['workflows'][0]
        workflow['nodes'] = [node for node in workflow['nodes'] if node['id'] != 'publish']
        workflow['edges'] = [edge for edge in workflow['edges'] if 'publish' not in (edge['from'], edge['to'])]
        draft.write_bytes(canonical_bytes(pack))
        for pinned in (False, True):
            with self.subTest(pinned=pinned):
                self.store = ConfigurationStore(self.folder / str(pinned) / 'config.json')
                self.run_cli('configure', '--pack', APP / 'examples/minimal/pack.json')
                if pinned:
                    self.run_cli('configure', '--pin', draft)
                before = self.store.load().generation
                args = ('--active', 'lab-notes@1.0.1') if pinned else ('--pack', draft)
                result = self.run_cli('configure', *args, expected=1)
                self.assertIn('higher major version', result.stderr)
                loaded = self.store.load()
                self.assertEqual(loaded.generation, before)
                evidence = EvidenceResolver(loaded.catalog).resolve('t3-local', None, 'root', 'inspected', [
                    {'rawText': '[workflow:lab-notes/publish-note/publish] Archive', 'status': 'completed'}])
                self.assertEqual(evidence['reportedProgress'], {'publish': 'finished'})

    def test_already_registered_active_downgrade_reports_migration_without_rewriting_snapshot(self):
        self.activate()
        newer=example();newer['version']='2.1.1'
        workflow=newer['workflows'][0]
        workflow['nodes'].append({'id':'extra','kind':'step','label':'Extra compatible step'})
        workflow['edges'].append({'from':'delivery','to':'extra'})
        self.activate(newer)
        old=self.store.load()
        effective,snapshots,registry,warnings=prepare(old,active=['field-lab@2.1.0'])
        self.assertIn('migration-required:field-lab/delivery/extra',warnings)
        with self.store.lock(): self.store.publish(old,effective,snapshots,registry)
        self.assertEqual(self.store.load().catalog.active_versions['field-lab'],'2.1.0')

    def test_major_workflow_rename_applies_replacement_suggestion_atomically(self):
        minimal = APP / 'examples/minimal/pack.json'
        self.run_cli('configure', '--pack', minimal, '--use-suggestions', 'lab-notes')
        pack = load_pack(minimal).pack
        pack['version'] = '2.0.0'
        pack['workflows'][0]['id'] = 'issue-note'
        pack['suggestedBindings']['rootDefault'] = 'issue-note'
        draft = self.folder / 'major.json'; draft.write_bytes(canonical_bytes(pack))
        before = self.store.path.read_bytes()
        args = ('--pack', draft, '--use-suggestions', 'lab-notes')
        self.run_cli('validate', *args)
        self.assertEqual(self.store.path.read_bytes(), before)
        result = json.loads(self.run_cli('configure', *args).stdout)
        self.assertIn('migration-required:lab-notes/publish-note', result['warnings'])
        loaded = self.store.load()
        self.assertEqual(loaded.source_bindings['t3-local']['rootDefault'], 'lab-notes/issue-note')
        observed = EvidenceResolver(loaded.catalog, source_bindings=loaded.source_bindings).resolve('t3-local', None, 'root', 'absent', [])
        self.assertEqual(observed['workflow']['resolvedRef'], 'lab-notes@2.0.0/issue-note')

    def test_explicit_null_settings_fail_without_creating_configuration(self):
        path = self.folder / 'settings.json'; path.write_text('null')
        for operation in ('validate', 'configure'):
            with self.subTest(operation=operation):
                self.run_cli(operation, '--settings', path, expected=1)
                self.assertFalse(self.store.path.exists())
        self.run_cli('configure')
        before = self.store.path.read_bytes()
        for operation in ('validate', 'configure'):
            self.run_cli(operation, '--settings', path, expected=1)
            self.assertEqual(self.store.path.read_bytes(), before)

    def test_validation_and_publication_agree_at_permanent_registry_limit(self):
        old = fallback()
        registry, snapshots = dict(old.registry), dict(old.snapshots)
        for index in range(4095):
            pack = {'schemaVersion':1, 'id':'history', 'version':f'1.0.{index}', 'title':'History',
                    'workflows':[{'id':'flow', 'title':'Flow', 'entryNode':'done', 'starterBrief':'Done',
                                  'guides':{}, 'nodes':[{'id':'done','kind':'end','label':'Done'}], 'edges':[]}]}
            raw = canonical_bytes(pack); identity = digest(raw)
            registry[f'history@1.0.{index}'] = identity; snapshots[identity] = pack
        for identity, pack in snapshots.items():
            target = self.store.artifact('snapshots', identity)
            target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(canonical_bytes(pack))
        instructions = digest(old.instructions)
        target = self.store.artifact('instructions', instructions)
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(old.instructions)
        generation = canonical_bytes({'schemaVersion':1, 'previous':None, 'registry':registry,
                                      'effective':old.effective, 'instructions':instructions})
        target = self.store.artifact('generations', digest(generation))
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(generation)
        self.store.path.write_bytes(canonical_bytes({'schemaVersion':1, 'generation':digest(generation)}))
        self.assertEqual(len(self.store.load().registry), 4096)
        self.run_cli('validate')
        before = self.store.path.read_bytes()
        for operation in ('validate', 'configure'):
            result = self.run_cli(operation, '--pack', APP / 'examples/minimal/pack.json', expected=1)
            self.assertIn('registry exceeds 4096', result.stderr)
            self.assertEqual(self.store.path.read_bytes(), before)

    def test_direct_monitor_entry_does_not_write_import_bytecode(self):
        source = self.folder / 'app'
        shutil.copytree(APP, source, ignore=shutil.ignore_patterns('tests', '__pycache__', 'firstpick-simplified'))
        env = dict(self.env); env.pop('PYTHONDONTWRITEBYTECODE', None)
        result = subprocess.run([sys.executable, str(source / 'monitor.py'), '--help'],
                                env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(source.rglob('*.pyc')), [])

    def test_doctor_capabilities_are_separate_and_fixture_is_not_live_verification(self):
        self.activate()
        report=json.loads(self.run_cli('doctor','--smoke').stdout)
        self.assertEqual(report['configuration'],'valid-fixed-generation')
        self.assertTrue(report['readOnlyPlatform'].startswith('landlock-abi-'))
        self.assertEqual(report['connection'],'not-requested');self.assertEqual(report['structuredPlan'],'unknown');self.assertEqual(report['markers'],'unknown')
        self.assertEqual(report['fixture']['status'],'passed');self.assertFalse(report['fixture']['liveVerification']);self.assertNotEqual(report['fixture']['port'],8876)
        self.run_cli('doctor','--database',self.folder/'statev2.sqlite',expected=1)
        self.run_cli('doctor','--smoke','--smoke-port','8876',expected=1)

    def test_doctor_invalid_config_preserves_separate_capability_results(self):
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text('{}')
        report=json.loads(self.run_cli('doctor','--smoke',expected=1).stdout)
        self.assertEqual(report['configuration'],'invalid')
        self.assertTrue(report['readOnlyPlatform'].startswith('landlock-abi-'))
        self.assertEqual(report['connection'],'not-requested')
        self.assertEqual(report['markers'],'unknown')
        self.assertEqual(report['fixture']['status'],'not-run')

    def test_doctor_port_collision_leaves_occupied_socket_alive(self):
        self.activate()
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1',0));occupied.listen()
            port=occupied.getsockname()[1]
            report=json.loads(self.run_cli('doctor','--smoke','--smoke-port',port,expected=1).stdout)
            self.assertEqual(report['fixture']['status'],'failed')
            with socket.create_connection(('127.0.0.1',port),timeout=1): pass
            self.assertEqual(occupied.getsockname()[1],port)

    def test_deliberate_source_diagnosis_redacts_every_private_display_field(self):
        fixture=Fixture(self.folder)
        try:
            fixture.thread('private-root',title='PRIVATE TITLE');fixture.run('run','private-root',1,'running')
            fixture.plan('plan','private-root','run',[('[workflow:field-lab/delivery/prototype] PRIVATE STEP','running')]);fixture.commit()
            self.activate(settings=settings(self.folder))
            result=self.run_cli('doctor','--source-check')
            report=json.loads(result.stdout)
            self.assertEqual(report['connection'],'connected');self.assertEqual(report['structuredPlan'],'observed');self.assertEqual(report['markers'],'observed')
            self.assertEqual(report['resolvedMarkerCount'],1)
            self.assertEqual(report['planStatuses'],{'observation':'observed','recognized':['running'],'unrecognizedPresent':False,'scope':'sampled-preview'})
            for private in (SECRET,'PRIVATE TITLE','PRIVATE STEP','Inventory app','private-root',str(self.folder),'prototype'):
                self.assertNotIn(private,result.stdout+result.stderr)
        finally: fixture.db.close()

    def test_configured_server_landlock_uses_fixed_catalog_and_private_paths_stay_off_wire(self):
        fixture=Fixture(self.folder);proc=None
        try:
            fixture.thread('custom');fixture.run('run','custom',1,'running');fixture.plan('plan','custom','run',[
                ('[workflow:field-lab/delivery/triage] Scope','completed'),
                ('[workflow:field-lab/delivery/prototype] Prototype','running'),
                ('[workflow:field-lab/delivery/docs] Docs','running')]);fixture.commit()
            self.activate(settings=settings(self.folder))
            proc,port=cli.start_fixture_server(self.store.path,0)
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f'http://127.0.0.1:{port}/api/state',timeout=5) as response: state=json.load(response)
            self.assertEqual(state['source']['id'],'lab')
            self.assertEqual(state['agents'][0]['reportedProgress'],{'triage':'finished','prototype':'ongoing','docs':'ongoing'})
            self.assertEqual(state['agents'][0]['workflow']['resolvedRef'],'field-lab@2.1.0/delivery')
            with opener.open(f'http://127.0.0.1:{port}/',timeout=5) as response: page=response.read()
            for private in (str(self.folder),'statev2.sqlite','selectedSource',SECRET): self.assertNotIn(private.encode(),page)
            # Publishing changes the next process, never the catalog of this one.
            self.store.rollback()
            with opener.open(f'http://127.0.0.1:{port}/',timeout=5) as response: self.assertEqual(response.read(),page)
        finally:
            if proc: cli.stop_fixture_server(proc)
            fixture.db.close()


if __name__ == '__main__': unittest.main()
