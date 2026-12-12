"""Small helpers shared by everything: levels, formatting, safe file IO."""
import os, json, datetime

IS_WIN = os.name == 'nt'

LEVELS = ['noise', 'debug', 'info', 'warn', 'error', 'fatal']


def level_num(name):
    try:
        return LEVELS.index(name)
    except ValueError:
        return 2


def now_stamp():
    return datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S')


def human_size(n):
    if n is None:
        return '-'
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024:
            return ('%d %s' % (n, unit)) if unit == 'B' else ('%.1f %s' % (n, unit))
        n /= 1024.0
    return '%.1f PB' % n


def gb(n):
    return (n or 0) / 1024.0 ** 3


def fmt_dur(sec):
    if sec is None:
        return '-'
    sec = int(sec)
    if sec < 60:
        return '%ds' % sec
    if sec < 3600:
        return '%dm %02ds' % (sec // 60, sec % 60)
    return '%dh %02dm' % (sec // 3600, (sec % 3600) // 60)


def fmt_time(ts):
    return datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M') if ts else '-'


def decode(b):
    try:
        return b.decode('utf-8')
    except UnicodeDecodeError:
        return b.decode('cp1252', 'replace')


def read_text(path, max_bytes=None):
    with open(path, 'rb') as fh:
        data = fh.read(max_bytes) if max_bytes else fh.read()
    if data.startswith(b'\xef\xbb\xbf'):
        data = data[3:]
    elif data.startswith((b'\xff\xfe', b'\xfe\xff')):
        return data.decode('utf-16', 'replace')
    return decode(data)


def load_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except Exception:
        return default


def save_json(path, data, indent=1):
    """Atomic write: a crash or power loss mid-write never leaves half a file."""
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=indent, default=str)
    os.replace(tmp, path)


def newest(paths):
    best = None
    for p in paths:
        try:
            m = os.path.getmtime(p)
        except OSError:
            continue
        if best is None or m > best[0]:
            best = (m, p)
    return best[1] if best else None
