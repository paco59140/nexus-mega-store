import json
import re

from ...compose import Context, build, load_yaml
from ...models import Manifest
from .base import Adapter, adapter, clean, reader


@adapter
class ComposeRepo(Adapter):
    """Dépôt communautaire : tout fichier Compose, un par dossier."""
    format, label = "compose", "Docker Compose"
    sparse = ["*.yml", "*.yaml", "*.conf", "*.json", "*.toml"]

    def entries(self, tree):
        return iter(p for p in tree.match(r"(?:.*/)?(?:docker-)?compose\.ya?ml") if not re.match(r"(tests?|\.github)/", p))

    def parse(self, tree, entry):
        base = entry.rsplit("/", 1)[0] if "/" in entry else ""
        folder = base.rsplit("/", 1)[-1] or "application"
        raw = tree.read(entry) or ""
        data = load_yaml(raw)
        title = re.match(r"# nexus-name: (.{1,80})\n", raw)  # nom saisi lors d'un import dans l'interface
        name = title[1] if title else str((data or {}).get("name") or folder) if isinstance(data, dict) else folder
        readme = tree.read(f"{base}/README.md".lstrip("/")) or ""
        return build(data, Context(**reader(tree, base)), key=re.sub(r"[^a-z0-9]+", "-", folder.lower()).strip("-"), name=name, description=clean(re.sub(r"[#*`]", "", readme), 800), template_url=tree.file_url(entry))


@adapter
class Nexus(Adapter):
    """Manifestes NEXUS : apps/<nom>/nexus.json ou .yml."""
    format, label = "nexus", "Manifestes NEXUS"
    sparse = ["*.json", "*.yml", "*.yaml"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?(?:nexus|[\w.-]+\.nexus)\.(?:json|ya?ml)"))

    def parse(self, tree, entry):
        raw = tree.read(entry) or ""
        m = Manifest.model_validate(json.loads(raw) if entry.endswith(".json") else load_yaml(raw))
        names = {s.name for s in m.services}
        if m.web and m.web.service not in names:
            raise ValueError("web.service ne correspond à aucun service")
        if not m.services:
            m.missing.append("aucun service")
        return m
