"""Import catalogs to a temporary Gatalog file and compare counts. Usage: python3 -I tests/test_import.py file.CTF ..."""
import os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from gatalog.db import CatalogDB
from gatalog.importer import import_ctf

for p in sys.argv[1:]:
    out = os.path.join(tempfile.mkdtemp(), 'x.gatalog')
    t = time.time()
    import_ctf(p, out)
    db = CatalogDB.open(out)
    n, f, s = db.totals()
    ents = db.conn.execute('SELECT COUNT(*) FROM entry WHERE is_dir=0').fetchone()[0]
    th = sum(db.conn.execute(f'SELECT COUNT(*) FROM thumb_{d.id}').fetchone()[0] for d in db.discs())
    hits = db.search('readme')[:2]
    print(f'{os.path.basename(p)}: {n} discs, {f} files (entries {ents}), {th} thumbs, {os.path.getsize(out)/1e6:.1f} MB, '
          f'{time.time()-t:.1f}s, search readme -> {[(e.name, d) for e, d in hits]}')
    assert f == ents
    db.close()
