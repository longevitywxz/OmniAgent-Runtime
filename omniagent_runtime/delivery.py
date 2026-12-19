"""Pure oa-delivery/1 stages shared by the workflow and its final-file check."""
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import stat

from omniagent.policy import parse

SCHEMA = 'oa-delivery/1'
SIDES = ('orders', 'rates')
FILES = ('report.json', 'report.csv', 'report.md')
DECIMAL = re.compile(r'[+-]?[0-9]{1,18}(?:\.[0-9]{1,8})?')
UNKNOWN = frozenset(('na','n/a','none','null','unknown','nan','?','-','--','—','未知','缺失','未提供'))


def bounded_read(path, limit):
    if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('A regular non-symlink file is required')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('File exceeds byte budget')
    return raw


def digest(raw):
    return sha256(raw).hexdigest()


def json_text(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def policy_from(raw):
    if raw.startswith(b'\xef\xbb\xbf'):
        raise ValueError('Policy must be UTF-8 without BOM')
    p = parse(raw.decode('utf-8'))
    if type(p) is not dict or set(p) != {'schema','sources','join','group','left','right','unit'} or p['schema'] != SCHEMA:
        raise ValueError('Invalid oa-delivery/1 policy')
    sources = p['sources']
    if type(sources) is not dict or set(sources) != set(SIDES):
        raise ValueError('Policy must declare orders and rates')
    for name in sources.values():
        if (not _name(name) or name.startswith('.') or Path(name).name != name
                or any(c in name for c in '<>:"/\\|?*') or not name.lower().endswith('.csv')
                or re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]',name.split('.')[0].upper())):
            raise ValueError('Sources must be same-directory CSV file names')
    if sources['orders'].casefold() == sources['rates'].casefold():
        raise ValueError('Sources must be distinct files')
    for k in ('join','group'):
        columns = p[k]
        if (type(columns) is not list or not 1 <= len(columns) <= 16 or any(not _name(x) for x in columns)
                or len(columns) != len(set(columns))):
            raise ValueError('Join and group require distinct nonempty column names')
    if any(not _name(p[k]) for k in ('left','right','unit')):
        raise ValueError('Invalid value or unit column')
    for fields in (p['join']+p['group']+[p['left']],p['join']+[p['right'],p['unit']]):
        if len(fields)!=len({field.casefold() for field in fields}):
            raise ValueError('Selected columns must have distinct roles within each source')
    return p


def _name(value):
    return type(value) is str and 1<=len(value)<=128 and value.isprintable() and value == value.strip()


def _identity_value(value):
    return bool(value) and value.isprintable() and value==value.strip() and value.casefold() not in UNKNOWN


def _label(value):
    return (1 <= len(value) <= 64 and _identity_value(value) and value[0].isalnum()
            and all(c.isalnum() or c in ' ._-' for c in value))


def _table(raw, wanted, deadline):
    if b'\x00' in raw:
        raise ValueError('CSV contains NUL')
    stream = StringIO(raw.decode('utf-8-sig'), newline='')
    reader = csv.reader(stream, strict=True)
    columns = next(reader, [])
    if (not 1 <= len(columns) <= 32 or any(not _name(x) for x in columns)
            or len(columns) != len({x.casefold() for x in columns}) or not wanted.issubset(columns)):
        raise ValueError('Invalid or missing CSV columns')
    rows = []
    indexes = [(key, i) for i, key in enumerate(columns) if key in wanted]
    for record in reader:
        deadline()
        if len(rows) >= 2000 or len(record) != len(columns):
            raise ValueError('CSV width or row budget exceeded')
        rows.append({key: record[i] for key, i in indexes})
    if not rows:
        raise ValueError('Each CSV must contain a data row')
    return rows


def read_tables(raws, p, deadline):
    return {
        'orders': _table(raws['orders'], set(p['join'] + p['group'] + [p['left']]), deadline),
        'rates': _table(raws['rates'], set(p['join'] + [p['right'], p['unit']]), deadline),
    }


def _scaled(raw):
    if not DECIMAL.fullmatch(raw):
        raise ValueError('Expected a signed decimal with up to 18 integer and 8 fractional digits')
    whole, _, fraction = raw.lstrip('+-').partition('.')
    value = int(whole) * 10**8 + int(fraction.ljust(8, '0'))
    return -value if raw.startswith('-') else value


def join_tables(tables, p, deadline):
    indexed = {}
    for name in SIDES:
        by_key = {}
        for n, row in enumerate(tables[name], 1):
            deadline()
            key = tuple(row[k] for k in p['join'])
            if not all(_identity_value(x) for x in key) or key in by_key:
                raise ValueError('Joint key missing, padded or duplicated')
            by_key[key] = (n, row)
        indexed[name] = by_key
    if indexed['orders'].keys() != indexed['rates'].keys():
        raise ValueError('Joint key sets differ')
    joined = []
    for key, (i, order) in indexed['orders'].items():
        deadline()
        j, rate = indexed['rates'][key]
        group = [order[k] for k in p['group']]
        unit = rate[p['unit']]
        if not all(_label(x) for x in [*group, unit]):
            raise ValueError('Invalid or missing group/unit label')
        joined.append(dict(group=group, unit=unit, left=_scaled(order[p['left']]),
                           right=_scaled(rate[p['right']]), ref=[i,j]))
    return joined


def _number(total):
    integer, fraction = divmod(abs(total), 10**16)
    tail = f'{fraction:016d}'.rstrip('0')
    return ('-' if total < 0 else '') + str(integer) + ('.' + tail if tail else '')


def aggregate(joined, hashes, deadline):
    groups = {}
    for row in joined:
        deadline()
        key = tuple(row['group'])
        group = groups.setdefault(key, dict(unit=row['unit'], total=0, refs=[]))
        if group['unit'] != row['unit']:
            raise ValueError('A group mixes units')
        group['total'] += row['left'] * row['right']
        group['refs'].append(row['ref'])
    rows = [dict(group=list(key), total=_number(value['total']), unit=value['unit'], refs=value['refs'])
            for key, value in sorted(groups.items())]
    return dict(schema=SCHEMA, sources=hashes, rows=rows)


def render(report):
    csv_text = StringIO(newline='')
    writer = csv.writer(csv_text, lineterminator='\n')
    writer.writerow(('group','total','unit','refs'))
    md = ['| group | total | unit | refs |', '| --- | --- | --- | --- |']
    for row in report['rows']:
        fields = (' / '.join(row['group']), row['total'], row['unit'],
                  ';'.join(f'{a}:{b}' for a,b in row['refs']))
        writer.writerow(fields)
        md.append('| ' + ' | '.join(fields) + ' |')
    return {'report.json': json_text(report) + '\n', 'report.csv': csv_text.getvalue(),
            'report.md': '\n'.join(md) + '\n'}


def check_directory(out, artifacts):
    if out.is_symlink() or not out.is_dir() or set(p.name for p in out.iterdir()) != set(FILES):
        raise ValueError('Delivery directory must contain exactly the three report files')
    for name in FILES:
        actual = bounded_read(out/name, 4*1024*1024).decode('utf-8')
        if name == 'report.json':
            if json_text(parse(actual)) != json_text(parse(artifacts[name])):
                raise ValueError('Report JSON differs from verified output')
        elif actual.replace('\r\n','\n') != artifacts[name]:
            raise ValueError(f'{name} differs from verified output')
