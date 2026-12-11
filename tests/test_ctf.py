"""Every disc of every sample catalog must parse and its file count must equal the header's total.
Usage: python3 -I tests/test_ctf.py [file.CTF ...]   (default: all of sample/)"""
import glob
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from gatalog.ctf import CtfCatalog, Disc  # noqa: E402


def check(path):
    n_disc = n_files = n_thumbs = 0
    with CtfCatalog(path) as cat:
        for rec in cat.records():
            if not isinstance(rec, Disc):
                continue
            files = list(rec.root_files())
            for f in rec.folders():
                files += f.files
            n_thumbs += sum(1 for f in files if f.thumb)
            assert len(files) == rec.file_count, f'{path}: {rec.name}: {len(files)} != {rec.file_count}'
            n_disc += 1
            n_files += len(files)
    return n_disc, n_files, n_thumbs


if __name__ == '__main__':
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'sample')
    paths = sys.argv[1:] or sorted(p for p in glob.glob(root + '/**/*', recursive=True)
                                   if p.lower().endswith(('.ctf', '.bak')) and '/app/' not in p)
    for p in paths:
        t = time.time()
        d, f, th = check(p)
        print(f'OK {os.path.relpath(p)}: {d} discs, {f} files, {th} thumbnails, {time.time() - t:.1f}s')
