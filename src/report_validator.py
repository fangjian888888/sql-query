"""Generate safe alternative layouts from verified row metadata."""
from src.report_transform import transform
from src.report_planner import rule_plan


def compatible(rows, profile, plan):
    out = {}
    cols=profile['columns']
    base=rule_plan('',profile)
    dims=[c['name'] for c in cols if c['kind'] in ('text','time')]
    nums=[c['name'] for c in cols if c['kind'] in ('money','number','percent')]
    for layout in ('detail','pivot','rank','trend','group','multi','record','kpi'):
        p=dict(base,layout=layout,dimensions=[],measures=[],labels={c['name']:c['label'] for c in cols},groups={})
        if layout=='pivot':p.update(dimensions=dims[:2],measures=nums[:1])
        elif layout in ('rank','trend','group'):p.update(dimensions=dims[:1],measures=nums[:1])
        elif layout=='multi':p.update(dimensions=dims[:1],measures=nums[:5])
        elif layout=='kpi':p.update(measures=nums[:5])
        elif layout=='record' and len(rows)!=1:continue
        try:out[layout]=transform(rows,profile,p)
        except (ValueError,KeyError,TypeError):pass
    if 'detail' not in out:
        p=dict(base,layout='detail',dimensions=[],measures=[])
        out['detail']=transform(rows,profile,p)
    return out
