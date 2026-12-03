"""Latest-observation conversation browsing with local-calendar and project facets."""
from collections import Counter
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .decoders.chatgpt import PROJECT_ID_SQL, PROJECT_NAME_SQL, SHARED_CONVERSATION_ID_SQL


def query_library(database, labels, *, query='', limit=50, offset=0, identity_scope=None,
                  snapshot_id=None, provider=None, source_keys=(), latest_only=False, month=None, date_from=None, date_to=None, project=None, time_zone='UTC', shared_only=False):
    try:
        zone = ZoneInfo(time_zone)
        for value in (date_from, date_to):
            if value and date.fromisoformat(value).isoformat() != value:
                raise ValueError()
        if month:
            if len(month) != 7 or date.fromisoformat(month+'-01').strftime('%Y-%m') != month:
                raise ValueError()
        if date_from and date_to and date_from > date_to:
            raise ValueError()
    except (ValueError, TypeError, ZoneInfoNotFoundError) as error:
        raise ValueError('日期、月份范围或时区无效。') from error
    params=[]
    scope=''
    if snapshot_id is not None:
        scope+=' AND s.id=?';params.append(snapshot_id)
    if identity_scope:
        scope+=' AND so.identity_scope=?';params.append(identity_scope)
    if provider:
        scope+=' AND so.provider=?';params.append(provider)
    if source_keys:
        slots = ",".join("?" for _ in source_keys)
        scope += f" AND so.source_key IN ({slots})"
        params.extend(source_keys)
    if latest_only and snapshot_id is None:
        scope += ''' AND s.id=(SELECT newer.id FROM snapshots newer WHERE newer.source_id=s.source_id
                      ORDER BY newer.captured_at_us DESC, newer.id DESC LIMIT 1)'''
    where = ''
    match_cte = ''
    match_params = []
    if shared_only:
        scope_where = f""" AND o.provider='openai' AND EXISTS (SELECT 1 FROM source_records share
            WHERE share.snapshot_id=o.snapshot_id AND share.record_kind='shared_conversation'
            AND ({SHARED_CONVERSATION_ID_SQL})=ci.native_id)"""
    else:
        scope_where = ''
    if query:
        escaped=query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
        literal='%'+escaped+'%'
        params.append(literal)
        if len(query)<=2:
            match="sd.content LIKE ? ESCAPE '\\'";params.append(literal)
        else:
            match_cte = '''matched AS MATERIALIZED (
                SELECT rowid AS id FROM message_fts WHERE message_fts MATCH ?
            ), '''
            match_params.append('"'+query.replace('"','""')+'"')
            match = 'EXISTS (SELECT 1 FROM matched WHERE matched.id=sd.id)'
        where=f''' AND (cv.title LIKE ? ESCAPE '\\' OR EXISTS (
            SELECT 1 FROM node_identities ni
            CROSS JOIN node_observations no ON no.node_identity_id=ni.id AND no.snapshot_id=o.snapshot_id
            CROSS JOIN message_observations mo ON mo.snapshot_id=no.snapshot_id AND mo.message_identity_id=no.message_identity_id
            CROSS JOIN search_documents sd ON sd.message_version_id=mo.message_version_id
            WHERE ni.conversation_identity_id=ci.id AND {match}))'''
    rows=database.execute(f'''WITH {match_cte}observed AS (
      SELECT co.*,so.identity_scope,so.provider,so.source_key,row_number() OVER(PARTITION BY co.conversation_identity_id
          ORDER BY s.captured_at_us DESC,s.id DESC) AS rank
      FROM conversation_observations co JOIN snapshots s ON s.id=co.snapshot_id JOIN sources so ON so.id=s.source_id
      WHERE 1=1 {scope})
      SELECT ci.id AS conversation_row_id,ci.identity_key,ci.native_id,cv.title,cv.create_time,cv.update_time,
          o.snapshot_id,o.identity_scope,o.provider,o.source_key,
          CASE WHEN o.provider='openai' THEN {PROJECT_ID_SQL} END AS native_project_id,
          CASE WHEN o.provider='openai' THEN {PROJECT_NAME_SQL} END AS exported_project_name
      FROM observed o JOIN conversation_identities ci ON ci.id=o.conversation_identity_id
      JOIN conversation_versions cv ON cv.id=o.conversation_version_id
      WHERE o.rank=1 {where} {scope_where}
      ORDER BY coalesce(cv.update_time,cv.create_time,0) DESC,ci.identity_key''', [*match_params, *params]).fetchall()
    items=[];months=Counter();projects={}
    for row in rows:
        item=dict(row)
        native=item.pop('native_project_id')
        exported=item.pop('exported_project_name')
        key=item['identity_scope']+':'+str(native) if native else None
        item['project_id']=key
        item['project_name']=labels.get(key) or exported or ('项目 '+str(native)[-8:] if native else None)
        if key:
            facet=projects.setdefault(key,dict(id=key,name=item['project_name'],identity_scope=item['identity_scope'],count=0))
            facet['count']+=1
        timestamp=item['update_time'] if item['update_time'] is not None else item['create_time']
        try:
            day=datetime.fromtimestamp(timestamp,zone).date().isoformat() if timestamp and timestamp>0 else None
        except (ValueError, OverflowError, OSError):
            day=None
        item['activity_date']=day
        if day:months[day[:7]]+=1
        items.append(item)
    filtered=[item for item in items if
        (not month or (item['activity_date'] and item['activity_date'].startswith(month))) and
        (not date_from or (item['activity_date'] and item['activity_date']>=date_from)) and
        (not date_to or (item['activity_date'] and item['activity_date']<=date_to)) and
        (not project or (item['project_id'] is None if project=='__none__' else item['project_id']==project))]
    total=len(filtered)
    page = filtered[offset:offset+limit]
    add_previews(database, page, query)
    return dict(items=page,
        pagination=dict(limit=limit,offset=offset,total=total,next_offset=offset+limit if offset+limit<total else None),
        facets=dict(months=[dict(value=value,count=count) for value,count in sorted(months.items(),reverse=True)],
                    projects=sorted(projects.values(),key=lambda item:(item['name'],item['id']))),
        filters=dict(identity_scope=identity_scope,snapshot_id=snapshot_id,month=month,date_from=date_from,
                     date_to=date_to,project=project,time_zone=time_zone,date_basis='last_activity'))


def add_previews(database, items, query):
    sources = []
    for item in items:
        row_id = item.pop("conversation_row_id")
        if query or not item["title"]:
            sources.append((row_id, item["snapshot_id"], item))
    if not sources:
        return

    coordinates = ",".join("(?,?)" for _ in sources)
    rows = database.execute(f"""
        WITH page(conversation_id, snapshot_id) AS (VALUES {coordinates}),
        candidates AS (
            SELECT p.conversation_id, p.snapshot_id, mi.identity_key,
                   sd.content, instr(lower(sd.content), lower(?)) AS hit,
                   cb.depth, mo.id, sd.author_role
            FROM page p
            CROSS JOIN node_identities ni ON ni.conversation_identity_id=p.conversation_id
            CROSS JOIN node_observations no ON no.node_identity_id=ni.id AND no.snapshot_id=p.snapshot_id
            CROSS JOIN message_observations mo ON mo.snapshot_id=no.snapshot_id AND mo.message_identity_id=no.message_identity_id
            CROSS JOIN message_identities mi ON mi.id=mo.message_identity_id
            CROSS JOIN search_documents sd ON sd.message_version_id=mo.message_version_id
            LEFT JOIN current_branch_nodes cb ON cb.node_identity_id=ni.id
                AND cb.snapshot_id=p.snapshot_id AND cb.conversation_identity_id=p.conversation_id
            WHERE length(trim(sd.content))>0
        ), ranked AS (
            SELECT *, row_number() OVER (
                PARTITION BY conversation_id, snapshot_id
                ORDER BY depth IS NULL, author_role IS NOT 'user', depth, id
            ) AS position
            FROM candidates
            WHERE (?='' AND depth IS NOT NULL AND author_role IN ('user','assistant'))
               OR (?<>'' AND hit>0)
        )
        SELECT conversation_id, snapshot_id, identity_key, hit,
               substr(content, max(1, hit-48), 180) AS preview
        FROM ranked WHERE position=1
    """, [value for row_id, snapshot_id, _ in sources for value in (row_id, snapshot_id)]
         + [query, query, query])
    by_id = {(row_id, snapshot_id): item for row_id, snapshot_id, item in sources}
    for row in rows:
        item = by_id[(row["conversation_id"], row["snapshot_id"])]
        preview = " ".join(row["preview"].split())
        item["preview"] = ("…" if row["hit"] > 49 else "") + preview
        if query:
            item["matched_message_id"] = row["identity_key"]
