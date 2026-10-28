"""Latest-observation conversation browsing with local-calendar and project facets."""
from collections import Counter
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


PROJECT_ID_SQL = """coalesce(json_extract(cv.raw_json,'$.project_id'),json_extract(cv.raw_json,'$.project.id'),
            CASE WHEN json_extract(cv.raw_json,'$.conversation_template_id') LIKE 'g-p-%'
                 THEN json_extract(cv.raw_json,'$.conversation_template_id') END,
            CASE WHEN json_extract(cv.raw_json,'$.gizmo_type')='project' THEN json_extract(cv.raw_json,'$.gizmo_id') END)"""

def query_library(database, labels, *, query='', limit=50, offset=0, identity_scope=None,
                  snapshot_id=None, month=None, date_from=None, date_to=None, project=None, time_zone='UTC'):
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
    where=''
    if query:
        escaped=query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
        literal='%'+escaped+'%'
        params.append(literal)
        if len(query)<=2:
            match="sd.content LIKE ? ESCAPE '\\'";params.append(literal)
        else:
            match='sd.id IN (SELECT rowid FROM message_fts WHERE message_fts MATCH ?)'
            params.append('"'+query.replace('"','""')+'"')
        where=f''' AND (cv.title LIKE ? ESCAPE '\\' OR EXISTS (
            SELECT 1 FROM node_identities ni
            CROSS JOIN node_observations no ON no.node_identity_id=ni.id AND no.snapshot_id=o.snapshot_id
            CROSS JOIN message_observations mo ON mo.snapshot_id=no.snapshot_id AND mo.message_identity_id=no.message_identity_id
            CROSS JOIN search_documents sd ON sd.message_version_id=mo.message_version_id
            WHERE ni.conversation_identity_id=ci.id AND {match}))'''
    rows=database.execute(f'''WITH observed AS (
      SELECT co.*,so.identity_scope,row_number() OVER(PARTITION BY co.conversation_identity_id
          ORDER BY s.captured_at_us DESC,s.id DESC) AS rank
      FROM conversation_observations co JOIN snapshots s ON s.id=co.snapshot_id JOIN sources so ON so.id=s.source_id
      WHERE 1=1 {scope})
      SELECT ci.identity_key,ci.native_id,cv.title,cv.create_time,cv.update_time,o.snapshot_id,o.identity_scope,
          {PROJECT_ID_SQL} AS native_project_id,
          coalesce(json_extract(cv.raw_json,'$.project_name'),json_extract(cv.raw_json,'$.project.name')) AS exported_project_name
      FROM observed o JOIN conversation_identities ci ON ci.id=o.conversation_identity_id
      JOIN conversation_versions cv ON cv.id=o.conversation_version_id
      WHERE o.rank=1 {where}
      ORDER BY coalesce(cv.update_time,cv.create_time,0) DESC,ci.identity_key''',params).fetchall()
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
    return dict(items=filtered[offset:offset+limit],
        pagination=dict(limit=limit,offset=offset,total=total,next_offset=offset+limit if offset+limit<total else None),
        facets=dict(months=[dict(value=value,count=count) for value,count in sorted(months.items(),reverse=True)],
                    projects=sorted(projects.values(),key=lambda item:(item['name'],item['id']))),
        filters=dict(identity_scope=identity_scope,snapshot_id=snapshot_id,month=month,date_from=date_from,
                     date_to=date_to,project=project,time_zone=time_zone,date_basis='last_activity'))
