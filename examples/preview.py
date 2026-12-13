"""Render two real, offline graph runs as a standalone review page."""
import asyncio
from html import escape
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from graph_host import ExtractiveModel, supervise


class WrongMonth(ExtractiveModel):
    async def generate(self, ctx):
        step = await super().generate(ctx)
        if self.plan['description'] == 'shipping':
            step.payload[0]['ref'] = 'R1'
        return step


def section(result, ident):
    good = result['allowed']
    title = '两项通过，可以交付' if good else '运输记录错引，汇总已暂停'
    note = ('核验器逐项复查合并前的实际输出。展开下方明细，查看每条结论对应的原始行。' if good
            else '运输分支在修正后仍将 11 月的记录指向 10 月的 R1。实验室分支已通过，整份汇总没有输出。')
    branches = {b['name']: b for b in result['branches']}
    items = ''
    for name,label in [('shipping','运输时效'), ('laboratory','实验室浓度')]:
        node = branches[name]
        passed = node['status']=='DELIVERED'
        state = '通过' if passed else '待复核'
        items += f'<div class="node {"ok" if passed else "bad"}"><strong>{label}</strong><span>{state} · {escape(node["code"])}</span></div>'
    outcome = '允许交付' if good else '暂停交付'
    body = ''
    if good:
        for key,title2,fields in [('shipping','运输时效',['route','month','carrier','transit']),
                                  ('laboratory','实验室浓度',['sample','batch','method','concentration'])]:
            body += f'<h3>{title2}</h3>'
            for row in result['output'][key]['records']:
                labels = ' · '.join(escape(row[k]) for k in fields[:-1])
                value = escape(row[fields[-1]]+' '+row['unit'])
                body += f'<div class="line"><span>{labels}</span><b>{value}</b><code>{escape(row["ref"])}</code></div>'
    else:
        body = '<h3>为什么不能合并？</h3><p>此例在生成运输报告时故意改变引用。报告中的 East 路线要求 2026 年 11 月，证据应为 R3。一次局部通过不能替代整份核验。</p>'
    raw = escape(json.dumps(result,ensure_ascii=False,indent=2))
    return f"""<section id="{ident}"><h1>{title}</h1><p>{note}</p>
    <div class="flow"><div class="source">按预设范围核对<small>2 个任务</small></div>
    <div class="split">{items}</div><div class="end">{outcome}<small>最终核验</small></div></div>
    {body}<details><summary>查看执行记录与策略摘要</summary><pre>{raw}</pre></details></section>"""


async def render(folder):
    with TemporaryDirectory() as tmp:
        tasks=['shipping','laboratory']
        good=await supervise(tasks,tmp)
        bad=await supervise(tasks,tmp,model='wrong-month-v1',factory=WrongMonth)
    assert good['allowed'] and bad['output'] is None
    folder.mkdir(parents=True, exist_ok=True)
    template=Path(__file__).with_name('preview.html').read_text('utf8')
    content=section(good,'passed')+section(bad,'held')
    (folder/'OmniAgent-preview.html').write_text(template.replace('<!--views-->',content),'utf8')


if __name__=='__main__':
    asyncio.run(render(Path(sys.argv[1])))
