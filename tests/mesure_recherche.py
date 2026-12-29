"""Temps de recherche avec 10 000 fiches ou plus : vrai serveur, vraies fiches et copies créées pour la mesure (jamais livrées), Docker simulé.

Usage : python tests/mesure_recherche.py <nexus.db synchronisée> [nombre de fiches]
"""
import pathlib
import shutil
import sqlite3
import statistics as st
import sys
import tempfile
import time

import e2e_server as e

sys.stdout.reconfigure(encoding="utf-8")
tmp = pathlib.Path(tempfile.mkdtemp(prefix="nexus-mesure-"))
db = tmp / "nexus.db"
con = sqlite3.connect(sys.argv[1])
con.execute("VACUUM INTO ?", (str(db),))
con.close()
con = sqlite3.connect(db)
real = con.execute("SELECT count(*) FROM apps").fetchone()[0]
cols = [r[1] for r in con.execute("PRAGMA table_info(apps)")]
fts = [r[1] for r in con.execute("PRAGMA table_info(apps_fts)")]
goal = int(sys.argv[2]) if len(sys.argv) > 2 else 10000
need, k = max(0, goal - real), 0
while need > k * real:
    n, k = min(real, need - k * real), k + 1
    sel = ",".join(f"id||'-copie{k}'" if x == "id" else f"name||' copie {k}'" if x == "name" else x for x in cols)
    con.execute(f"INSERT INTO apps({','.join(cols)}) SELECT {sel} FROM apps WHERE id NOT LIKE '%-copie%' LIMIT {n}")
    fsel = ",".join(f"{x}||'-copie{k}'" if i == 0 else x for i, x in enumerate(fts))
    con.execute(f"INSERT INTO apps_fts({','.join(fts)}) SELECT {fsel} FROM apps_fts WHERE {fts[0]} NOT LIKE '%-copie%' LIMIT {n}")
con.execute("DELETE FROM users")  # la copie repart sans compte : la mesure crée le sien
con.commit()
con.close()
c = e.build(tmp / "s", db).setup().c if (tmp / "s").mkdir() is None else None
print(f"{real} fiches réelles + {need} copies créées pour la mesure = {real + need}")
med = []
for u in ["", "?q=photo", "?q=media%20server&state=installable", "?q=zz", "?q=gestion%20de%20documents", "?category=ai&sort=name", "?badge=ugreen&license=open&max_memory=2048", "?page=100", "/jellyfin"]:
    url, t = "/api/catalog/apps" + u, []
    c.get(url)
    for _ in range(25):
        a = time.perf_counter()
        r = c.get(url)
        t.append((time.perf_counter() - a) * 1000)
        assert r.status_code == 200, r.text
    med.append(st.median(t))
    print(f"{url:70} médiane {med[-1]:6.1f} ms  max {max(t):6.1f} ms  résultats : {r.json().get('total', 1)}")
for url in ("/api/catalog/shelves", "/api/catalog/meta", "/api/dashboard"):
    a = time.perf_counter()
    c.get(url)
    b = time.perf_counter()
    c.get(url)
    print(f"{url:70} premier appel {(b - a) * 1000:6.1f} ms, suivant {(time.perf_counter() - b) * 1000:6.1f} ms")
print(f"Médiane des {len(med)} recherches : {st.median(med):.1f} ms, la plus lente : {max(med):.1f} ms")
shutil.rmtree(tmp, ignore_errors=True)
