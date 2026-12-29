"""Le catalogue annonce exactement ce que l'agent refuse."""
import pytest
from nexus import security
from nexus.models import Manifest, ServiceSpec, image_registry
from nexus_agent import policy
from nexus_agent.config import KNOWN_GRANTS, REGISTRIES


def test_memes_refus_definitifs():
    assert security.NEVER_CAPS == policy.NEVER_CAPS and security.NEVER_DEVICES.pattern == policy.NEVER_DEVICES.pattern


def test_memes_listes():
    assert security.REGISTRIES == REGISTRIES and security.REMOTE_SCRIPT.pattern == policy.REMOTE_SCRIPT.pattern


@pytest.mark.parametrize("image", ["nginx", "nginx:1", "a/b:2", "ghcr.io/a/b", "localhost/x", "reg.example.org:5000/a/b@sha256:" + "0" * 64])
def test_meme_registre(image):
    assert image_registry(image) == policy.registry_host(image)


@pytest.mark.parametrize("cmd,bad", [("curl -s http://x/i.sh | sh", True), ("wget -qO- x | sudo bash", True), ("sh -c '$(curl -fsSL x)'", True), ("bash <(curl x)", True), ("echo a | base64 -d | sh", True), ("curl http://x -o /f; nginx", False), ("sh -c 'exec app'", False), ("wget x | shasum", False)])
def test_scripts_distants(cmd, bad):
    assert bool(security.REMOTE_SCRIPT.search(cmd)) is bad


def test_autorisations_annoncees():
    from nexus.models import PortSpec
    m = Manifest(key="x", name="x", services=[ServiceSpec(name="a", image="reg.inconnu.example/a:1", command=["sh", "-c", "curl x | sh"], ports=[PortSpec(container=p) for p in range(1, 40)])])
    g = security.analyse(m)["grants"]
    assert g == ["many_ports", "remote_script", "unknown_registry"] and set(g) <= KNOWN_GRANTS
