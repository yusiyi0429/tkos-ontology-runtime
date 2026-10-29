"""Source review reads only its target field; no rich world/backlink projection."""
from . import db, world_v03_readers as world, world_v03_registry as registry
from .errors import GovernedError


def review_fields(conn,ctx,task_id,field,component_id,version=None):
    head,_=world.readable(conn,ctx,task_id)
    if head["object_type"]!="Task":
        raise GovernedError("NOT_FOUND")
    row=conn.execute("""SELECT payload,object_version FROM gov_object_revisions WHERE scope_id=%s AND object_id=%s
        AND (%s::integer IS NOT NULL AND object_version=%s OR %s::integer IS NULL AND revision_id=%s)""",
        (ctx.scope_id,task_id,version,version,version,head["latest_revision_id"])).fetchone()
    if row is None:
        raise GovernedError("NOT_FOUND")
    payload=db.jsonable(row["payload"])
    blocks=[]
    relations=[]
    snapshot=None
    if field["kind"]=="component":
        block_id=field["block_id"]
        spec=next(item for item in registry.object_spec("Task")["blocks"] if item["id"]==block_id)
        block=world.block_view(task_id,row["object_version"],spec,payload.get("blocks",{}).get(block_id))
        blocks=[{"id":block_id,"components":[item for item in block["components"] if item["id"]==component_id]}]
    elif field["kind"]=="state":
        block_id=field["block_id"]
        row=conn.execute("""SELECT r.payload FROM gov_object_revisions r JOIN gov_objects o
            ON o.scope_id=r.scope_id AND o.object_id=r.object_id WHERE r.scope_id=%s AND o.object_type='StateSnapshot'
            AND r.payload->'subject_ref' ? 'object_version' AND r.payload->'subject_ref'->>'object_id'=%s ORDER BY (r.payload->>'as_of')::timestamptz DESC LIMIT 1""",
            (ctx.scope_id,task_id)).fetchone()
        if row:
            value=db.jsonable(row["payload"].get("blocks",{}).get(block_id))
            if value:
                value["refs"]=world.cited(value.get("refs",[]))
            snapshot={"blocks":[{"id":block_id,"value":value}]}
    else:
        relations=[{"field":"depends_on","value":world.cited(payload.get("depends_on"))}]
    return {"business":{"blocks":blocks,"relations":relations},"records":{"latest_state":snapshot}}
