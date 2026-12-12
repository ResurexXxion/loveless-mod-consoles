"""Self-contained HTML reports in the Loveless Gaming look: a session post-mortem, an analysed log, or a pre-flight.

One file, no external requests (fonts fall back to system fonts), dark by default with a light variant.
"""
import html, os, time

from .util import fmt_dur, level_num
from .history import verdict_label, cause_text
from .. import VERSION, BRAND, ORG, SITE, DISCORD, REPO

_LOGO = None


def logo_svg():
    global _LOGO
    if _LOGO is None:
        try:
            with open(os.path.join(os.path.dirname(__file__), 'logo.svg'), encoding='utf-8') as fh:
                _LOGO = fh.read().replace('<svg ', '<svg class="logo" aria-hidden="true" ', 1)
        except OSError:
            _LOGO = ''
    return _LOGO


CSS = """
:root{--bg:#0E0F13;--card:#16181F;--fg:#E9E7E2;--mut:#9A9CAA;--line:#262935;--ember:#FF5B3A;--amber:#FFB347;
--err:#FF6B5A;--warn:#FFB347;--info:#8AB4F8;--ok:#7BD88F;--chip:#22252F;--code:#1C1E26;--accent:#FFB347}
@media (prefers-color-scheme:light){:root{--bg:#F6F5F2;--card:#FFFFFF;--fg:#1A1B20;--mut:#5F616D;--line:#E2E0DA;
--err:#B3261E;--warn:#8A5A00;--info:#2F5D9E;--ok:#1E7B34;--chip:#EFEEE9;--code:#F1F0EB;--accent:#B4441E}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 Inter,system-ui,"Segoe UI",sans-serif}
main{max-width:1100px;margin:0 auto;padding:20px 16px 64px}
header{display:flex;align-items:center;gap:14px;padding-bottom:14px;border-bottom:2px solid var(--ember);margin-bottom:18px}
.logo{width:46px;height:46px;flex:none}.brand{font-weight:800;letter-spacing:.08em;text-transform:uppercase;font-size:13px;color:var(--accent)}
h1{font-size:24px;margin:0;line-height:1.2}h2{font-size:17px;margin:30px 0 10px;text-transform:uppercase;letter-spacing:.06em;color:var(--accent)}
.mut{color:var(--mut)}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:10px 0}
.v-crash{border-left:5px solid var(--err)}.v-clean{border-left:5px solid var(--ok)}.v-running,.v-unknown,.v-problems{border-left:5px solid var(--warn)}
.lvl{display:inline-block;min-width:52px;text-align:center;font-size:12px;font-weight:700;border-radius:6px;padding:1px 6px;margin-right:6px}
.fatal,.error{background:var(--err);color:#fff}.warn{background:var(--warn);color:#1A1B20}.info{background:var(--info);color:#0E0F13}
.debug,.noise{background:var(--chip);color:var(--mut)}
.new{font-size:11px;font-weight:800;color:var(--ember);margin-left:6px}.chip{background:var(--chip);border-radius:6px;padding:1px 6px;font-size:13px}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
th{color:var(--mut);font-weight:600}code,pre{font-family:Consolas,ui-monospace,monospace;font-size:13px;background:var(--code);border-radius:4px}
code{padding:0 4px}pre{padding:8px;overflow-x:auto;white-space:pre-wrap;word-break:break-all;margin:6px 0}
details summary{cursor:pointer}ul{margin:6px 0 0 18px;padding:0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px}
.kv{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 10px}.kv b{display:block;font-size:12px;color:var(--mut);font-weight:600}
.fix{margin-top:6px}.fix::before{content:"What to do: ";font-weight:700;color:var(--accent)}
footer{margin-top:40px;padding-top:12px;border-top:1px solid var(--line);font-size:13px}a{color:var(--accent)}
@media (max-width:600px){h1{font-size:20px}.logo{width:36px;height:36px}}
"""


def esc(x):
    return html.escape('' if x is None else str(x))


def lvl(l):
    return '<span class="lvl %s">%s</span>' % (esc(l), esc(l))


def page(title, game, body, scrubbed=False):
    return ''.join([
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>%s</title><style>%s</style></head><body><main>' % (esc(title), CSS),
        '<header>%s<div><div class="brand">%s</div><h1>%s</h1><div class="mut">%s &middot; %s %s &middot; %s%s</div></div></header>' % (
            logo_svg(), esc(BRAND), esc(title), esc(game), esc(BRAND), esc(VERSION), time.strftime('%Y-%m-%d %H:%M'),
            ' &middot; personal details removed' if scrubbed else ''),
        body,
        '<footer class="mut">Read-only report: %s never changes game, mod or Steam files. '
        'Help: <a href="%s">Discord</a> &middot; <a href="%s">%s</a> &middot; <a href="%s">source</a>. '
        'Not affiliated with any game publisher.</footer></main></body></html>' % (
            esc(BRAND), esc(DISCORD), esc(SITE), esc(ORG), esc(REPO)),
    ])


def session_body(pm, runs=None):
    run = pm.get('run') or {}
    s = pm.get('analysis') or {}
    h = []
    if run:
        v = run.get('verdict', 'unknown')
        if verdict_label(run) == 'CRASH(OK)':
            v = 'clean'
        h.append('<div class="card v-%s"><b>%s</b> &mdash; %s</div>' % (esc(v), esc(verdict_label(run)), esc(cause_text(run))))
        kv = [('Started', run.get('start')), ('Reached', run.get('phase_label')), ('Length', fmt_dur(run.get('duration')) if run.get('duration') else None),
              ('Start to in-game', fmt_dur(run['load_s']) if run.get('load_s') else None), ('Exit', run.get('exit')),
              ('Game version', run.get('game_version')), ('RAM peak', ('%s MB' % run['ram_peak_mb']) if run.get('ram_peak_mb') else None),
              ('VRAM peak', run.get('vram_peak')), ('Errors', run.get('errors')), ('New problems', run.get('new'))]
        for k, val in (run.get('extra') or {}).items():
            kv.append((k, val))
        h.append('<div class="grid">' + ''.join('<div class="kv"><b>%s</b>%s</div>' % (esc(k), esc(x)) for k, x in kv if x not in (None, '')) + '</div>')
    fat = s.get('fatal')
    if fat:
        h.append('<h2>What stopped the game</h2><div class="card v-crash"><b>%s</b><pre>%s</pre>%s</div>' % (
            esc(fat.get('title')), esc(fat.get('msg')), ('<div class="mut">mod: %s</div>' % esc(fat['mod'])) if fat.get('mod') else ''))
    for d in pm.get('dumps') or []:
        if d is (pm.get('dumps') or [None])[0]:
            h.append('<h2>Crash dumps</h2>')
        h.append('<div class="card v-crash"><b>%s</b> <span class="mut">%s</span><br>' % (esc(d.get('family_title')), esc(d.get('file'))))
        if d.get('code_name'):
            where = ('%s+0x%x' % (d['module'], d['offset'])) if d.get('module') else '0x%x' % (d.get('address') or 0)
            h.append('%s %s at <code>%s</code><br>' % (esc(d['code_name']), esc(d.get('av_kind') or ''), esc(where)))
        if d.get('meaning'):
            h.append('<div>%s</div>' % esc(d['meaning']))
        if d.get('advice'):
            h.append('<div class="fix">%s</div>' % esc(d['advice']))
        for n in d.get('notes', []):
            h.append('<div class="mut">%s</div>' % esc(n))
        for n in d.get('detail', []):
            h.append('<div>%s</div>' % esc(n))
        if d.get('stack_modules'):
            h.append('<details><summary>Modules on the crashing thread\'s stack</summary><pre>%s</pre></details>' % esc('\n'.join(d['stack_modules'])))
        h.append('</div>')
    if pm.get('reading'):
        h.append('<h2>Reading of the evidence</h2><div class="card"><ul>%s</ul><div class="mut">Inferred from the evidence above, not proven.</div></div>'
                 % ''.join('<li>%s</li>' % esc(x) for x in pm['reading']))
    for sec in s.get('sections') or []:
        h.append(section_html(sec))
    if run.get('changes_since_good'):
        h.append('<h2>Changed since the last good run (%s)</h2><div class="card"><ul>%s</ul></div>' % (
            esc(run.get('last_good')), ''.join('<li>%s</li>' % esc(x) for x in run['changes_since_good'])))
    if s.get('timeline'):
        h.append('<h2>Timeline</h2><div class="card"><table><tr><th>Phase</th><th>Took</th></tr>')
        for t in s['timeline']:
            h.append('<tr><td>%s</td><td>%s</td></tr>' % (esc(t['label']), esc(fmt_dur(t['duration']) if t.get('duration') else '-')))
        h.append('</table></div>')
    groups = [g for g in s.get('groups', []) if level_num(g['level']) >= level_num('warn')]
    if groups:
        h.append('<h2>Problems in the log (%d kinds)</h2>' % len(groups))
        for g in groups[:250]:
            h.append('<div class="card">%s<b>%s</b>%s <span class="mut">&times;%d%s</span>' % (
                lvl(g['level']), esc(g['title']), '<span class="new">NEW</span>' if g.get('new') else '', g['count'],
                (' &middot; <span class="chip">%s</span>' % esc(g['mod'])) if g.get('mod') else ''))
            if g.get('expected'):
                h.append('<div class="mut">expected by the pre-flight: %s</div>' % esc(g['expected']))
            if g.get('explain'):
                h.append('<div>%s</div>' % esc(g['explain']))
            if g.get('fix'):
                h.append('<div class="fix">%s</div>' % esc(g['fix']))
            h.append('<details><summary>Log line</summary><pre>%s</pre>%s</details></div>' % (
                esc(g['msg']), ('<pre>%s</pre>' % esc('\n'.join(g['trace']))) if g.get('trace') else ''))
    if pm.get('events'):
        h.append('<h2>Windows events</h2><div class="card"><table><tr><th>Time</th><th>What</th><th>Meaning</th></tr>')
        for e in pm['events'][:40]:
            h.append('<tr><td>%s</td><td>%s<br><span class="mut">%s</span></td><td>%s</td></tr>' % (
                esc(e['time'][:19]), esc(e['title']), esc(e['detail'][:200]), esc(e['meaning'])))
        h.append('</table></div>')
    if pm.get('saves'):
        h.append('<h2>Saves this session</h2><div class="card"><ul>%s</ul></div>' % ''.join(
            '<li>%s %s%s%s</li>' % (esc(e['time']), esc(e['save']), ' (backed up)' if e.get('backup') else '',
                                    (' <b>%s</b>' % esc(e['warning'])) if e.get('warning') else '') for e in pm['saves']))
    if pm.get('preflight'):
        h.append(preflight_body(pm['preflight']))
    if runs:
        h.append('<h2>Recent runs</h2><div class="card"><table><tr><th>Start</th><th>Result</th><th>Reached</th><th>Length</th><th>Errors</th><th>Cause</th></tr>')
        for r in list(reversed(runs))[:20]:
            h.append('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>' % (
                esc((r.get('start') or '')[:16]), esc(verdict_label(r).lower()), esc(r.get('phase_label')),
                esc(fmt_dur(r.get('duration'))), esc(r.get('errors')), esc((r.get('cause') or '')[:120])))
        h.append('</table></div>')
    unk = s.get('unclassified') or []
    if unk:
        h.append('<details class="card"><summary>Lines that look like problems but have no rule yet (%d)</summary><pre>%s</pre></details>' % (
            len(unk), esc('\n'.join('%5d  %s' % (c, t) for t, c in unk))))
    return ''.join(h)


def section_html(sec):
    h = ['<h2>%s</h2><div class="card">' % esc(sec.get('title'))]
    rows = sec.get('rows') or []
    if rows:
        h.append('<div style="overflow-x:auto"><table>')
        if sec.get('head'):
            h.append('<tr>%s</tr>' % ''.join('<th>%s</th>' % esc(x) for x in sec['head']))
        for r in rows[:300]:
            h.append('<tr>%s</tr>' % ''.join('<td>%s</td>' % esc(x) for x in r))
        h.append('</table></div>')
    if sec.get('lines'):
        h.append('<ul>%s</ul>' % ''.join('<li>%s</li>' % esc(x) for x in sec['lines']))
    if not rows and not sec.get('lines'):
        h.append('<span class="mut">%s</span>' % esc(sec.get('empty') or 'nothing recorded'))
    h.append('</div>')
    return ''.join(h)


def preflight_body(pf):
    h = ['<h2>Pre-flight (%s)</h2>' % esc(pf.get('when'))]
    c = pf.get('counts', {})
    h.append('<div class="mut">%d problem(s), %d warning(s), %d note(s)</div>' % (c.get('error', 0), c.get('warn', 0), c.get('info', 0)))
    for f in pf.get('findings', []):
        h.append('<div class="card">%s<b>%s</b>' % (lvl(f['level']), esc(f['title'])))
        if f.get('detail'):
            h.append('<div>%s</div>' % esc(f['detail']))
        if f.get('fix'):
            h.append('<div class="fix">%s</div>' % esc(f['fix']))
        items = f.get('items') or []
        if items:
            h.append('<details%s><summary>%d item(s)</summary><ul>%s</ul></details>' % (
                ' open' if len(items) <= 8 else '', len(items), ''.join('<li><code>%s</code></li>' % esc(i) for i in items[:300])))
        h.append('</div>')
    return ''.join(h)


def render_session(game, pm, runs=None, title=None, scrubbed=False):
    return page(title or '%s session report' % game, game, session_body(pm, runs), scrubbed)


def render_preflight(game, pf):
    return page('%s pre-flight' % game, game, preflight_body(pf))
