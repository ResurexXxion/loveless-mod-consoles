"""Game packs. Each sub-package defines `Pack` (a core.pack.GamePack subclass). Adding a game = adding a folder."""
import importlib, pkgutil


def all_packs(include_unfinished=True):
    """{id: Pack class}, in name order. Packs that fail to import are reported, not fatal."""
    out, errors = {}, {}
    for m in pkgutil.iter_modules(__path__):
        if not m.ispkg or m.name.startswith('_'):
            continue
        try:
            cls = importlib.import_module('%s.%s' % (__name__, m.name)).Pack
        except Exception as e:
            errors[m.name] = '%s: %s' % (type(e).__name__, e)
            continue
        if include_unfinished or cls.status == 'done':
            out[cls.id] = cls
    all_packs.errors = errors
    return dict(sorted(out.items(), key=lambda kv: kv[1].name.lower()))


all_packs.errors = {}
