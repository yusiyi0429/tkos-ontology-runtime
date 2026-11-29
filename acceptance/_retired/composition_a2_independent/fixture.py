"""Only synthetic identities and policies are bootstrapped, as the DB owner.

No business objects, source observations, compositions, signatures, commitments,
activations or successful action receipts are inserted by this setup. All those
must come from authenticated HTTP. Secrets stay in a private fixture file.
"""
from __future__ import annotations
from pathlib import Path
import uuid

import psycopg
from psycopg.types.json import Jsonb

from acceptance.protocol_a1_independent.support import Environment, private_json
from acceptance.protocol_a1_independent.control_adapter import ControlAdapter

A_CONTRACT = 'world.contract-a/0.1'
A_PROTOCOL = 'world.contract-a'
PROFILE = {'profile_id':'urn:world:experimental:method-profile:contract-a','revision':'0.1.0',
           'canonical_hash':'233185151b4f46ebc99962c915faa982c91eeb104744ac1f910757a92511bda8'}


def uid(): return str(uuid.uuid4())


def withdraw_domain_read_policy(env: Environment, f: dict, domain_name: str):
    """Synthetic owner policy change; no business rows or receipts are seeded.

    Use the same scope row fence as Runtime authentication. A later policy
    revision must replace, rather than union with, an earlier read grant.
    """
    from psycopg.rows import dict_row
    with psycopg.connect(env.values['MIGRATION_DATABASE_URL'],row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('app.runtime_write_capability','world-runtime-a1',true)")
        conn.execute("SELECT set_config('app.gov_control_plane','on',true)")
        conn.execute("SELECT set_config('app.governed_scope_id',%s,true)",(f['scope_id'],))
        conn.execute('SELECT scope_id FROM gov_scopes WHERE scope_id=%s FOR UPDATE',(f['scope_id'],))
        old=conn.execute('''SELECT * FROM gov_activation_policies
            WHERE scope_id=%s AND domain_id=%s ORDER BY policy_seq DESC LIMIT 1''',
            (f['scope_id'],f['domains'][domain_name])).fetchone()
        content=dict(old['content']);content['action_roles']=dict(content['action_roles'])
        content['action_roles']['read']=[]
        conn.execute('''INSERT INTO gov_activation_policies(policy_revision_id,scope_id,domain_id,
            policy_id,policy_seq,content,recorded_by) VALUES (%s,%s,%s,%s,%s,%s,%s)''',
            (uid(),f['scope_id'],f['domains'][domain_name],old['policy_id'],old['policy_seq']+1,
             Jsonb(content),f['actors']['ceo']['principal_id']))
        conn.execute('UPDATE gov_scopes SET auth_epoch=auth_epoch+1 WHERE scope_id=%s',(f['scope_id'],))


def register_contract(h, source: Path, f: dict, registry: dict):
    adapter=ControlAdapter(h,source,'memory_service_runtime.governed.control')
    tag=uuid.uuid4().hex[:10]
    common=['--scope-id',f['scope_id'],'--reason','Synthetic A2 independent scope registration']
    adapter.cli('a2-install-'+tag,['install-profile',*common],expected_exit=0)
    policy={'default_protocol':A_PROTOCOL,'default_contract_version':A_CONTRACT,
            'allow_legacy_create':False,'record_origin':'synthetic',
            'default_profile_ref':{k:PROFILE[k] for k in ('profile_id','revision')},
            'experimental':True,'notes':'Synthetic A2 independent test scope; no production authorization'}
    policy_file=h.private/('policy-'+tag+'.json');private_json(policy_file,policy)
    adapter.cli('a2-policy-'+tag,['install-policy',*common,'--content-json',str(policy_file)],expected_exit=0)
    registry_file=h.private/('registry-'+tag+'.json');private_json(registry_file,registry)
    adapter.cli('a2-registry-'+tag,['set-registry',*common,'--protocol-id',A_PROTOCOL,
                '--contract-version',A_CONTRACT,'--content-json',str(registry_file)],expected_exit=0)
