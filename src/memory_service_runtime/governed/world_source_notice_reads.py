"""New read-only purpose transaction, fixed by a live notification watch/lease."""
from contextlib import contextmanager
from datetime import datetime

import psycopg
from psycopg.rows import dict_row

from memory_service_runtime.config import db_connect_timeout, env_value
from . import db, protocol, world_v03_readers as world, world_v03_registry as registry
from .errors import GovernedError


class NoticeReader:
    def __init__(self,conn,context):
        self.conn,self.context=conn,context
        self.created={}

    def _data(self,kind,identifier=None,key=None,version=None):
        row=self.conn.execute("SELECT gov_source_notice_read(%s,%s::uuid,%s,%s) AS result",(kind,identifier,key,version)).fetchone()["result"]
        if row is None and kind=="receipt" and self.conn.execute("SELECT gov_source_notice_read(%s,NULL,NULL,NULL) AS result",("context",)).fetchone()["result"] is None:
            raise GovernedError("FORBIDDEN","This notification receipt read lost its authority.")
        if row is None and kind!="receipt":
            raise GovernedError("FORBIDDEN","This notification read no longer has its exact source authority.")
        return row

    def validate_scope(self,ctx,selection_id):
        current=self._data("context")
        expected=self.context
        fields=("scope_id","principal_id","selection_id","selection_version","watch_id")
        if any(current[key]!=expected[key] for key in fields) or ctx.scope_id!=expected["scope_id"] or ctx.principal_id!=expected["principal_id"] or str(selection_id)!=expected["selection_id"] or ctx.access_level!="read":
            raise GovernedError("FORBIDDEN")

    def imports(self):
        return self._data("imports")

    def work_item(self,item_id,version=None):
        value=self._data("work_item",str(item_id),version=version)
        self.created[str(item_id)]=datetime.fromisoformat(value["created_at"])
        return value

    def receipt(self,action_key=None,receipt_id=None):
        return self._data("receipt",str(receipt_id) if receipt_id else None,key=action_key)

    def execution_proof(self,action_key,request_digest,receipt):
        value=self.conn.execute("SELECT gov_source_notice_execution_proof(%s,%s,%s::uuid) AS result",
            (action_key,request_digest,receipt["receipt_id"] if receipt else None)).fetchone()["result"]
        if value is None:
            self._data("context")
        return value

    def event_links(self,event_id):
        return self._data("event_links",str(event_id))

    def task_fields(self,row,task_id,version=None):
        data=self._data("task_fields",str(row["import_id"]),version=version)
        binding=data["binding"]
        if str(task_id)!=data["task_id"] or not binding or binding["protocol_id"]!="tkos.world" or binding["contract_version"]!="tkos.world/0.3":
            raise GovernedError("NOT_FOUND")
        status,_=protocol._binding_interpretation(data["profile"],data["registry"],binding)
        if status!="world_v0_3":
            raise GovernedError("PROTOCOL_NOT_SUPPORTED")
        field,value=data["field"],data["value"]
        blocks,relations,snapshot=[],[],None
        if field["kind"]=="component":
            spec=next(item for item in registry.object_spec("Task")["blocks"] if item["id"]==field["block_id"])
            raw={"components":[value]} if value else {"components":[]}
            # block_view needs the normalized block shell, but returns only the
            # one permitted component to its review consumer.
            raw.update(text="",refs=[],artifacts=[])
            block=world.block_view(data["task_id"],data["object_version"],spec,raw)
            blocks=[{"id":field["block_id"],"components":block["components"]}]
        elif field["kind"]=="state":
            if value is not None:
                value["refs"]=world.cited(value.get("refs",[]))
                snapshot={"blocks":[{"id":field["block_id"],"value":value}]}
        else:
            relations=[{"field":"depends_on","value":world.cited(value)}]
        return {"business":{"blocks":blocks,"relations":relations},"records":{"latest_state":snapshot}}

    def pending_since(self,rows):
        values=[]
        for row in rows:
            for key in ("source_review","work_item"):
                reference=row.get(key)
                if reference and str(reference["item_id"]) in self.created:
                    values.append(self.created[str(reference["item_id"])] )
        return min(values) if values else None


@contextmanager
def read_context(task):
    with psycopg.connect(env_value("DATABASE_URL",required=True),row_factory=dict_row,connect_timeout=db_connect_timeout()) as conn:
        conn.read_only=True
        db.set_write_capability(conn)
        db.set_timeouts(conn)
        context=conn.execute("SELECT gov_source_notice_read_context(%s::uuid,%s::uuid) AS result",(task.task_id,task.lease_token)).fetchone()["result"]
        if context is None:
            raise GovernedError("FORBIDDEN","No current purpose-bound source read exists.")
        ctx=db.AuthContext(context["scope_id"],context["tenant_id"],context["company_id"],context["principal_id"],"human",context["auth_epoch"],[],"read")
        yield conn,ctx,NoticeReader(conn,context)
