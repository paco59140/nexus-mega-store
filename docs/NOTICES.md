# Notices et licences
NEXUS MEGA STORE est diffusé sous AGPL-3.0-only : voir `LICENSE`.

## Bibliothèques livrées dans NEXUS
Outils de développement non compris ; ils figurent dans `06_SBOM.json`.

| Bibliothèque | Version | Licence | Partie |
|---|---|---|---|
| '@types/react | 19.3.4 | MIT | frontend |
| annotated-doc | 0.0.7 | MIT | backend, docker-agent |
| annotated-types | 0.9.0 | MIT | backend, docker-agent |
| anyio | 4.16.0 | MIT | backend, docker-agent |
| argon2-cffi | 25.1.0 | MIT | backend |
| argon2-cffi-bindings | 26.2.0 | MIT | backend |
| asyncssh | 2.25.0 | EPL-2.0 OR GPL-2.0-or-later | backend |
| certifi | 2026.11.20 | Mozilla Public License 2.0 (MPL 2.0) | backend, docker-agent |
| cffi | 2.1.1 | MIT-0 | backend |
| click | 8.5.1 | BSD-3-Clause | backend, docker-agent |
| cookie | 1.1.1 | MIT | frontend |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause | backend |
| csstype | 3.2.4 | MIT | frontend |
| fastapi | 0.170.1 | MIT | backend, docker-agent |
| h11 | 0.16.0 | MIT License | backend, docker-agent |
| httpcore | 1.0.9 | BSD-3-Clause | backend, docker-agent |
| httpx | 0.29.0 | BSD-3-Clause | backend, docker-agent |
| idna | 3.22 | BSD-3-Clause | backend, docker-agent |
| lucide-react | 1.96.0 | ISC | frontend |
| opentelemetry-api | 1.46.2 | Apache-2.0 | backend, docker-agent |
| pycparser | 3.12 | BSD-3-Clause | backend |
| pydantic | 2.14.4 | MIT | backend, docker-agent |
| pydantic-core | 2.50.5 | MIT | backend, docker-agent |
| python-multipart | 0.0.37 | Apache-2.0 | backend |
| PyYAML | 6.0.5 | MIT License | backend |
| react | 19.3.1 | MIT | frontend |
| react-dom | 19.3.1 | MIT | frontend |
| react-router | 7.18.8 | MIT | frontend |
| react-router-dom | 7.18.8 | MIT | frontend |
| scheduler | 0.28.0 | MIT | frontend |
| set-cookie-parser | 2.7.3 | MIT | frontend |
| starlette | 1.11.2 | BSD-3-Clause | backend, docker-agent |
| typing-extensions | 4.16.0 | PSF-2.0 | backend, docker-agent |
| typing-inspection | 0.4.5 | MIT | backend, docker-agent |
| uvicorn | 0.58.0 | BSD-3-Clause | backend, docker-agent |

## Systèmes de base des images
Relevé dans les images AMD64 livrées (base de paquets Alpine).

| Élément | Licence |
|---|---|
| Alpine Linux, BusyBox, apk-tools, git | GPL-2.0-only |
| Python 3.12 | PSF-2.0 |
| nginx | BSD, 2 clauses |
| musl, krb5, expat, libffi, brotli, c-ares, nghttp2 | MIT |
| OpenSSL 3 | Apache-2.0 |
| readline, gdbm, gettext | GPL-3.0-or-later, LGPL-2.1-or-later pour libintl |
| libtirpc, pcre2, libuuid | BSD-3-Clause |
| xz, zstd, zlib, bzip2, curl, SQLite | licences permissives ou domaine public, selon les parties |
| Certificats d'autorités | MPL-2.0 |

**Obligation si vous publiez les images** : plusieurs de ces programmes sont sous GPL. Il faut indiquer où trouver leurs sources. Ce sont les paquets non modifiés d'Alpine Linux 3.24 : `https://gitlab.alpinelinux.org/alpine/aports` et `https://distfiles.alpinelinux.org`.

## Catalogues
NEXUS ne livre pas le contenu des catalogues : chaque serveur les lit à leur source, et la page **Sources** affiche leur licence.

Sur 55 sources, 15 ne déclarent aucune licence et une est sous PolyForm Strict. Leur lecture par chacun sur son serveur est une chose, leur redistribution en est une autre : **ne publiez jamais une base de catalogue déjà remplie.** Pour une distribution publique, vous pouvez désactiver ces sources par défaut.

## Noms et logos
Les noms et logos des applications appartiennent à leurs propriétaires. Leur présence n'indique aucun partenariat.
