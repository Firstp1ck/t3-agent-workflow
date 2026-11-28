"""Independent worked expectations at the actual SQLite/resolver/HTTP boundary."""
import copy
import hashlib
import http.client
import json
from pathlib import Path
import threading
import unittest

from test_monitor import FixtureCase, snapshot, by_id
import monitor as m
from catalog import Catalog, ValidationError, load_pack
from evidence import EvidenceResolver, agent_identity, valid_raw_id, MAX_AGENT_BYTES, MAX_ENVELOPE_BYTES

APP = Path(__file__).resolve().parents[1]


def worked_catalog():
    pack = load_pack(APP / 'tests/packs/accepted/worked-graph.json').pack
    return Catalog([*m.fixed_catalog().packs, pack], {'firstpick':'1.0.0', 'field-lab':'2.1.0'})


def full_snapshot(fixture, resolver=None, source='t3-local'):
    fixture.commit()
    conn = m.open_readonly(fixture.path)
    try:
        return m.read_snapshot(conn, resolver or EvidenceResolver(worked_catalog()), source)
    finally:
        conn.close()


class StrictResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.resolver = EvidenceResolver(worked_catalog())

    def resolve(self, texts, availability='inspected'):
        return self.resolver.resolve('t3-local','p1','root',availability,[{'rawText':text,'status':status} for text,status in texts])

    def test_every_attempt_precedes_lookup_and_binding(self):
        cases = [
            (['[workflow:bad]'], 'invalid-marker'),
            (['[workflow:field-lab/delivery/triage'], 'invalid-marker'),
            (['[workflow:field-lab/delivery/triage] [workflow:field-lab/delivery/docs]'], 'ambiguous-marker'),
            (['[workflow:main/step-1]', '[workflow:firstpick/main/step-1]'], 'ambiguous-marker'),
            (['[workflow:missing/delivery/triage]','[workflow:field-lab/delivery/docs]'], 'ambiguous-marker'),
            (['[workflow:field-lab/delivery/docs]', '[workflow:field-lab@2.1.0/delivery/prototype]'], 'ambiguous-marker'),
            (['[workflow:field-lab@2.0.0/delivery/docs]'], 'unresolved-marker'),
            (['[workflow:field-lab/delivery/DOcs]'], 'invalid-marker'),
            (['[workflow:field-lab/delivery/'+'a'*100+']'], 'invalid-marker'),
            (['[workflow:field-lab/delivery/döcs]'], 'invalid-marker'),
            (['[workflow:field-lab@02.1.0/delivery/docs]'], 'invalid-marker'),
            (['[workflow:hacker/step-1]'], 'unresolved-marker'),
            (['[workflow:explore/role-step-1]'], 'unresolved-marker'),
        ]
        for texts, expected in cases:
            with self.subTest(texts=texts):
                resolved=self.resolve([(text,'running') for text in texts])
                self.assertEqual(resolved['workflow']['resolution'],expected)
                self.assertIsNone(resolved['workflow']['resolvedRef'])
                self.assertEqual(resolved['reportedProgress'],{})
        # Malformation takes priority even when another step is ambiguous.
        self.assertEqual(self.resolve([('[workflow:bad]','running'),('[workflow:main/step-1][workflow:main/step-2]','running')])['workflow']['resolution'],'invalid-marker')

    def test_unknown_node_diagnostics_do_not_discard_known_nodes(self):
        resolved=self.resolve([('[workflow:field-lab/delivery/missing]','running'),('[workflow:field-lab/delivery/docs]','running')])
        self.assertEqual(resolved['reportedProgress'],{'docs':'ongoing'})
        self.assertEqual(resolved['diagnostics'],[{'code':'unknown-node','node':'missing'}])

    def test_legacy_aliases_and_status_vocabulary_are_explicit(self):
        for role,target in [('Explore','explore'),('general-purpose','general-purpose'),('web-fetch','web-fetch'),('main','main')]:
            node='step-1' if role=='main' else 'role-step-1'
            resolved=self.resolve([(f'[workflow:{role}/{node}]','inProgress')])
            self.assertEqual(resolved['workflow']['resolvedRef'],f'firstpick@1.0.0/{target}')
            self.assertEqual(resolved['reportedProgress'],{node:'ongoing'})
        resolved=self.resolve([('[workflow:field-lab/delivery/docs]','unrecognized')])
        self.assertEqual(resolved['reportedProgress'],{'docs':'unknown'})
        self.assertEqual(resolved['diagnostics'],[{'code':'unknown-status'}])

    def test_conflicting_duplicate_leaves_only_that_node_neutral(self):
        result=self.resolve([('[workflow:field-lab/delivery/docs]','completed'),('[workflow:field-lab/delivery/docs]','pending'),('[workflow:field-lab/delivery/prototype]','running')])
        self.assertEqual(result['reportedProgress'],{'prototype':'ongoing'})
        self.assertEqual(result['diagnostics'],[{'code':'conflicting-status','node':'docs'}])

    def test_explicit_source_project_binding_precedence_and_null(self):
        resolver=EvidenceResolver(worked_catalog(),source_bindings={'lab':{'rootDefault':'field-lab/delivery','childDefault':'field-lab/investigation'}},project_bindings={('lab','opaque:a'):{'rootDefault':None}})
        def ref(source,project,lineage):
            return resolver.resolve(source,project,lineage,'inspected',[])['workflow']['resolvedRef']
        self.assertIsNone(ref('lab','opaque:a','root'))
        self.assertEqual(ref('lab','opaque:a','subagent'),'field-lab@2.1.0/investigation')
        self.assertEqual(ref('lab','other','fork'),'field-lab@2.1.0/delivery')
        self.assertEqual(ref('t3-local','opaque:a','root'),'firstpick@1.0.0/main')
        self.assertEqual(resolver.resolve('lab','opaque:a','root','inspected',[{'rawText':'[workflow:field-lab/delivery/docs]','status':'running'}])['reportedProgress'],{'docs':'ongoing'})
        with self.assertRaises(ValidationError):
            EvidenceResolver(worked_catalog(),source_bindings={'lab:thread:b':{}})

    def test_invalid_unicode_ids_rejected_and_colon_raw_ids_allowed(self):
        for value in ['', 'x'*201,'bad\ud800','bad\udfff','line\n','line\u2028']:
            self.assertFalse(valid_raw_id(value))
            with self.assertRaises(ValueError):agent_identity('lab','thread',value)
        self.assertEqual(agent_identity('lab','thread','b:thread:c'),'lab:thread:b:thread:c')
        value=agent_identity('a'*32,'subagent','\U0001d538'*200)
        self.assertEqual(len(value),242)
        self.assertEqual(len(value.encode('utf-16-le'))//2,442)


class ObservationTests(FixtureCase):
    def test_worked_parent_parallel_nodes_and_child_are_independent(self):
        self.fx.thread('parent')
        self.fx.thread('researcher',parent='parent',title='PRIVATE PROMPT')
        self.fx.run('parent-run','parent',1,'running')
        self.fx.run('child-run','researcher',1,'running')
        self.fx.plan('parent-plan','parent','parent-run',[
            ('[workflow:field-lab/delivery/triage] Triage','completed'),
            ('[workflow:field-lab/delivery/prototype] Build','running'),
            ('[workflow:field-lab/delivery/docs] Write','running'),
            ('[workflow:field-lab/delivery/join] Compare','pending')])
        self.fx.plan('child-plan','researcher','child-run',[('[workflow:field-lab/investigation/investigate] Research','running')])
        agents=by_id(full_snapshot(self.fx))
        parent=agents['t3-local:thread:parent'];child=agents['t3-local:thread:researcher']
        self.assertEqual(parent['reportedProgress'],{'triage':'finished','prototype':'ongoing','docs':'ongoing','join':'pending'})
        self.assertEqual(child['reportedProgress'],{'investigate':'ongoing'})
        self.assertEqual((parent['runImpact'],child['runImpact']),(None,None))
        self.fx.request('child-approval','researcher','child-run','approval')
        self.fx.commit();agents=by_id(full_snapshot(self.fx))
        self.assertIsNone(agents['t3-local:thread:parent']['runImpact'])
        self.assertEqual(agents['t3-local:thread:researcher']['runImpact'],'waiting')
        self.fx.request('parent-approval','parent','parent-run','approval')
        agents=by_id(full_snapshot(self.fx));parent=agents['t3-local:thread:parent']
        self.assertEqual(parent['runImpact'],'waiting')
        self.assertEqual(parent['reportedProgress']['prototype'],'ongoing')
        self.assertEqual(parent['reportedProgress']['docs'],'ongoing')
        self.fx.db.execute("UPDATE orchestration_v2_projection_runs SET status='failed' WHERE run_id='parent-run'")
        agents=by_id(full_snapshot(self.fx))
        self.assertEqual(agents['t3-local:thread:parent']['runImpact'],'failed')
        self.assertEqual(agents['t3-local:thread:researcher']['runImpact'],'waiting')
        self.assertNotIn('PRIVATE PROMPT',m.wire_bytes(agents).decode())
        for a in agents.values():
            self.assertIsNone(a['runtimeRole'])
            self.assertNotIn('currentNode',a);self.assertNotIn('currentStep',a)

    def test_family_badge_and_merged_delegation_failure_do_not_become_run_impact(self):
        self.fx.thread('parent');self.fx.thread('child',parent='parent')
        self.fx.run('r1','parent',1,'completed');self.fx.run('r2','child',1,'completed')
        self.fx.plan('p1','parent','r1',[('[workflow:main/step-1] active','running')])
        self.fx.plan('p2','child','r2',[('[workflow:worker/role-step-1] active','running')])
        self.fx.subagent('task','parent',child='child',status='failed')
        agents=by_id(full_snapshot(self.fx))
        self.assertEqual(agents['t3-local:thread:child']['status'],'failed')
        self.assertIsNone(agents['t3-local:thread:child']['runImpact'])
        self.assertIsNone(agents['t3-local:thread:parent']['runImpact'])

    def test_orphan_keeps_child_lineage_and_uses_child_default_fork_uses_root(self):
        self.fx.thread('archived',archived=True)
        self.fx.thread('orphan',parent='archived')
        self.fx.thread('fork',parent='orphan',relationship='fork')
        self.fx.run('r1','orphan',1,'running')
        resolver=EvidenceResolver(worked_catalog(),source_bindings={'lab':{'childDefault':'field-lab/investigation','rootDefault':'field-lab/delivery'}})
        agents=by_id(full_snapshot(self.fx,resolver,'lab'))
        orphan=agents['lab:thread:orphan'];fork=agents['lab:thread:fork']
        self.assertIsNone(orphan['parentId']);self.assertEqual(orphan['lineageKind'],'subagent')
        self.assertEqual(orphan['workflow']['resolvedRef'],'field-lab@2.1.0/investigation')
        self.assertEqual(fork['lineageKind'],'fork')
        self.assertEqual(fork['workflow']['resolvedRef'],'field-lab@2.1.0/delivery')

    def test_invalid_utf8_sqlite_plan_cannot_supply_finished_evidence(self):
        self.fx.thread('root'); self.fx.run('r1','root',1,'running')
        self.fx.plan('older','root','r1',[('[workflow:main/step-2] Old','completed')])
        self.fx.plan('current','root','r1',[])
        malformed = b'{"steps":[{"text":"[workflow:main/step-1] bad \xff","status":"completed"}]}'
        self.fx.db.execute("UPDATE orchestration_v2_projection_plans SET payload_json=CAST(? AS TEXT) WHERE plan_id='current'", (malformed,))
        agent = full_snapshot(self.fx).agents[0]
        self.assertEqual(agent['planAvailability'], 'unreadable')
        self.assertEqual(agent['workflow']['resolution'], 'none')
        self.assertEqual(agent['reportedProgress'], {})
        self.assertEqual(agent['taskPlan'], [])
        self.assertEqual(agent['diagnostics'], [{'code':'plan-unreadable'}])

    def test_af01_unreadable_latest_payload_never_recovers_old_steps_or_defaults(self):
        self.fx.thread('root');self.fx.run('r1','root',1,'running')
        self.fx.plan('old','root','r1',[('[workflow:main/step-1] Old','completed')])
        self.fx.plan('new','root','r1',[])
        bad=['broken','{}','{"steps":[],"value":NaN}','{"steps":[],"steps":[]}','{"steps":{}}','{"steps":[null]}','{"steps":[{"text":"x"}]}','{"steps":[{"text":42,"status":"running"}]}','x'*(m.MAX_PLAN_PAYLOAD_BYTES+1)]
        for payload in bad:
            with self.subTest(payload=payload[:60]):
                self.fx.db.execute("UPDATE orchestration_v2_projection_plans SET payload_json=? WHERE plan_id='new'",(payload,))
                agent=full_snapshot(self.fx).agents[0]
                self.assertEqual(agent['planAvailability'],'unreadable')
                self.assertEqual(agent['workflow'],{'resolution':'none','requestedRef':None,'resolvedRef':None})
                self.assertEqual(agent['reportedProgress'],{})
                self.assertEqual(agent['diagnostics'],[{'code':'plan-unreadable'}])
                self.assertEqual(agent['taskPlan'],[])
        self.fx.db.execute("UPDATE orchestration_v2_projection_plans SET payload_json='{\"steps\":[]}' WHERE plan_id='new'")
        self.assertEqual(full_snapshot(self.fx).agents[0]['planAvailability'],'inspected')
        self.fx.run('r2','root',2,'running')
        agent=full_snapshot(self.fx).agents[0]
        self.assertEqual(agent['planAvailability'],'absent')
        self.assertEqual(agent['reportedProgress'],{})

    def test_runtime_display_surrogates_are_sanitized_before_utf8(self):
        self.fx.thread('root',payload=json.dumps({'lineage':{'relationshipToParent':None},'modelSelection':{'model':'broken\ud800'}}))
        agent=full_snapshot(self.fx).agents[0]
        self.assertEqual(agent['model'],'broken')
        self.assertIn(b'broken',m.wire_bytes(agent))




def maximum_pack():
    nodes=[{'id':f'n{i:03d}'+'x'*28,'kind':'step','label':f'Bounded step {i}'} for i in range(256)]
    return {'schemaVersion':1,'id':'p'*32,'version':'99999.99999.99999','title':'Maximum progress fixture',
            'workflows':[{'id':'w'*32,'title':'256 reported nodes','entryNode':nodes[0]['id'],'starterBrief':'Public fixture only.',
                          'guides':{},'nodes':nodes,'edges':[{'from':left['id'],'to':right['id']} for left,right in zip(nodes,nodes[1:])]}]}


def maximum_catalog():
    pack=maximum_pack()
    return Catalog([*worked_catalog().packs,pack],{'firstpick':'1.0.0','field-lab':'2.1.0',pack['id']:pack['version']})


def populate_maximum(fixture):
    wide='\U0001d538'
    def identifier(i):return f'{i:03d}'+wide*197
    pack=maximum_pack();workflow=pack['workflows'][0]
    steps=[]
    for i,node in enumerate(workflow['nodes']):
        # The first 25 previews hit the text ceiling. Evidence still spans all
        # 256 definitions after that display budget is consumed.
        text=f"[workflow:{pack['id']}@{pack['version']}/{workflow['id']}/{node['id']}] "
        steps.append(((wide*240+text) if i<25 else text,'completed' if i%3 else 'inProgress'))
    steps.extend([(f"[workflow:{pack['id']}@{pack['version']}/{workflow['id']}/{'z'*31+str(i)}]",'running') for i in range(4)])
    fixture.db.execute('UPDATE projection_projects SET project_id=?,title=?',(wide*200,wide*80))
    for i in range(400):
        tid=identifier(i)
        fixture.thread(tid,parent=identifier(0) if i else None,title=wide*200,project=wide*200,model=wide*80)
        fixture.run(identifier(i),tid,1,'running',model=wide*80)
        fixture.plan(f'p{i}',tid,identifier(i),steps)
        if i:fixture.subagent(f's{i}',identifier(0),child=tid,status='running',title=wide*200,model=wide*80)
    fixture.commit()


class MaximumWireTests(FixtureCase):
    def test_mandatory_constructor_and_actual_400_agent_http_response(self):
        populate_maximum(self.fx)
        sampler=m.StateSampler(self.fx.path,self.dir,catalog=maximum_catalog(),source_id='a'*32)
        state=sampler.state()
        self.assertEqual(state['connection']['status'],'connected')
        self.assertEqual(len(state['agents']),400)
        mandatory=[{k:v for k,v in agent.items() if k!='taskPlan'} | {'taskPlan':[]} for agent in state['agents']]
        maximum=max(len(m.wire_bytes(agent)) for agent in mandatory)
        self.assertLess(maximum,MAX_AGENT_BYTES)
        self.assertTrue(all(len(agent['reportedProgress'])==256 for agent in state['agents']))
        self.assertTrue(all(len(agent['diagnostics'])==4 for agent in state['agents']))
        self.assertTrue(all(agent['previewTruncated'] for agent in state['agents']))
        self.assertTrue(all(len(m.wire_bytes(agent))<=MAX_AGENT_BYTES for agent in state['agents']))
        # Every optional field is present at its maximum semantic length. A
        # longest escaped JSON character uses two bytes; astral IDs use four.
        maximal=copy.deepcopy(mandatory[-1])
        maximal['workflow']['resolution']='unresolved-marker'
        maximal['workflow']['requestedRef']='p'*32+'@99999.99999.99999/'+'w'*32
        maximal['workflow']['resolvedRef']=maximal['workflow']['requestedRef']
        maximal['diagnostics']=[{'code':'conflicting-status','node':'z'*32,'ref':'p'*32+'@99999.99999.99999/'+'w'*32} for _ in range(4)]
        maximal['id']=agent_identity('a'*32,'subagent','\U0001d538'*200)
        maximal['parentId']=agent_identity('a'*32,'subagent','\U0001d538'*200)
        maximal['runId']='\U0001d538'*200
        maximal['reportedProgress']={node['id']:'finished' for node in maximum_pack()['workflows'][0]['nodes']}
        maximal['provider']='antigravity';maximal['providerLabel']='Antigravity'
        maximal['lineageKind']='subagent';maximal['planAvailability']='unreadable';maximal['status']='finished'
        maximal['createdAt']='2026-11-27T01:00:00.123456789+01:00'
        maximal['updatedAt']='2026-11-27T01:00:00.123456789+01:00'
        maximal['reason']='Waiting for a runtime request'
        maximal['activity']='Turn completed; follow-up queued; delegate completed; a delegate is still active'
        maximal['runImpact']='blocked';maximal['runtimeStatus']='x'*32
        self.assertLess(len(m.wire_bytes(maximal)),MAX_AGENT_BYTES)
        envelope={k:v for k,v in state.items() if k!='agents'} | {'agents':[]}
        self.assertLess(len(m.wire_bytes(envelope)),MAX_ENVELOPE_BYTES)
        server=m.MonitorServer(0,sampler,m.ThemeCache(self.dir))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=10)
            conn.request('GET','/api/state')
            response=conn.getresponse();body=response.read();conn.close()
            self.assertEqual(response.status,200)
            self.assertLess(len(body),14*1024*1024)
            self.assertEqual(len(json.loads(body)['agents']),400)
            print(f'W3 maximum wire={len(body)} mandatory={maximum} conservative-mandatory={len(m.wire_bytes(maximal))} envelope={len(m.wire_bytes(envelope))} record={max(len(m.wire_bytes(a)) for a in state["agents"])} previews={len(state["agents"][-1]["taskPlan"])}',flush=True)
        finally:
            server.shutdown();server.server_close();thread.join(5)

    def test_legacy_file_provenance_is_untouched(self):
        self.assertEqual(hashlib.sha256((APP/'index.html').read_bytes()).hexdigest(),'aec989e6eae62bd0e6194e1662b64015d040fe94689ce0a2878f8e5695b2d367')


if __name__=='__main__':unittest.main()
