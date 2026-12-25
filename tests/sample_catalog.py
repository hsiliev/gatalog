"""A small catalog with every kind of row, for the tests."""
import base64
import os

from gatalog.db import CatalogDB
from gatalog.importer import scan_folder

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMxTpsJAAISATdat5F+AAAAAElFTkSuQmCC")


def write_tree(root, files):
    for rel, data in files:
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)


def make_catalog(tmp, name="Sample"):
    """Group "Trips" with disc "Italy 2019" (Photos/Rome/a.jpg with a thumbnail, Photos/b.txt, readme.md) and the
    ungrouped imported disc "Loose" (noext). Returns (open db, {disc name: id})."""
    italy, loose = os.path.join(tmp, "italy"), os.path.join(tmp, "loose")
    write_tree(italy, (("Photos/Rome/a.jpg", b"x" * 100), ("Photos/b.txt", b"hello"), ("readme.md", b"r")))
    write_tree(loose, (("noext", b"n"),))
    db = CatalogDB.create(os.path.join(tmp, name + ".gatalog"), name)
    a = scan_folder(db, italy, "Italy 2019", label="ITALY", thumbnails=False)
    b = scan_folder(db, loose, "Loose", thumbnails=False)
    photo = db.search("a.jpg")[0][0]
    db.conn.execute("UPDATE disc SET grp='Trips', comment='Summer' WHERE id=?", (a,))
    db.conn.execute("UPDATE disc SET source='ctf' WHERE id=?", (b,))
    db.conn.execute("UPDATE entry SET info='640 x 480', has_thumb=1 WHERE id=?", (photo.id,))
    db.add_thumbs(a, [(photo.id, PNG, "image/png", 1, 1)])
    db.conn.commit()
    return db, {"Italy 2019": a, "Loose": b}
