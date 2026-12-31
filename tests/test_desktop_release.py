"""Release boundaries: committed versions, exact assets, and draft-only uploads."""
from __future__ import annotations

import json
import shutil

import pytest
from markdown_it import MarkdownIt

from desktop.scripts import release_artifacts as release


@pytest.fixture
def release_root(tmp_path):
    root = tmp_path / "repository"
    for name in (
        "desktop/package.json", "desktop/package-lock.json", "desktop/release-notes.md",
        "frontend/package.json", "frontend/package-lock.json", "pyproject.toml", "uv.lock",
        "src/pulsara_agent/__init__.py",
    ):
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(release.ROOT / name, destination)
    return root


def test_versions_match_real_committed_metadata_and_tag(release_root):
    version = json.loads((release_root / "desktop/package.json").read_text())["version"]
    assert release.check_versions(release_root, f"v{version}") == version
    with pytest.raises(ValueError):
        release.check_versions(release_root, "v0.0.0-alpha.0")
    path = release_root / "src/pulsara_agent/__init__.py"
    original = path.read_bytes()
    path.write_text('__version__ = "0.0.0a0"\n')
    with pytest.raises(ValueError):
        release.check_versions(release_root)
    path.write_bytes(original)
    assert release.check_versions(release_root) == version


def test_assembly_requires_and_copies_exactly_four_installers(release_root, tmp_path):
    source, output = tmp_path / "artifacts", tmp_path / "output"
    version = json.loads((release_root / "desktop/package.json").read_text())["version"]
    tag = f"v{version}"
    names = release.installer_names(version)
    assert set(names) == {
        f"Pulsara-{version}-macos-arm64.dmg", f"Pulsara-{version}-windows-x64.exe",
        f"Pulsara-{version}-linux-amd64.deb", f"Pulsara-{version}-linux-arm64.deb",
    }
    for index, name in enumerate(names):
        path = source / f"runner-{index}" / name
        path.parent.mkdir(parents=True)
        path.write_bytes(f"installer {index}".encode())
    with (release_root / "desktop/release-notes.md").open("a") as template:
        template.write("\n\n[fixture](https://example.test/notes/{{version}})\n")
    files = release.assemble(release_root, source, output, tag, "plumliu/pulsara-agent")
    assert [path.name for path in files] == list(names)
    assert sorted(path.name for path in output.iterdir()) == sorted([*names, "release-notes.md"])
    for index, name in enumerate(names):
        assert (output / name).read_bytes() == f"installer {index}".encode()
    notes = (output / "release-notes.md").read_text()
    tokens = MarkdownIt().parse(notes)
    urls = [
        link.attrGet("href") for token in tokens for link in token.children or []
        if link.type == "link_open"
    ]
    assert f"https://example.test/notes/{version}" in urls
    downloads = [url for url in urls if "/releases/download/" in url]
    assert sorted(downloads) == sorted(
        f"https://github.com/plumliu/pulsara-agent/releases/download/{tag}/{name}" for name in names
    )
    extra = source / "unsupported.AppImage"
    extra.write_bytes(b"unexpected")
    rejected = tmp_path / "rejected"
    with pytest.raises(ValueError):
        release.assemble(release_root, source, rejected, tag, "plumliu/pulsara-agent")
    assert not rejected.exists()
    extra.unlink()
    (source / "runner-2" / names[2]).unlink()
    with pytest.raises(ValueError):
        release.assemble(release_root, source, rejected, tag, "plumliu/pulsara-agent")
    assert not rejected.exists()


@pytest.mark.parametrize("existing", [None, True, False])
@pytest.mark.parametrize(("version", "prerelease"), [("0.1.0-alpha.2", True), ("0.3.0", False)])
def test_github_draft_create_retry_and_published_refusal(tmp_path, monkeypatch, existing, version, prerelease):
    tag = f"v{version}"
    remote = None if existing is None else {
        "tag_name": tag, "draft": existing, "prerelease": not prerelease,
        "assets": [], "html_url": "https://github.com/plumliu/pulsara-agent/releases/tag/test",
    }
    calls = []
    files = []
    for name in release.installer_names(version):
        path = tmp_path / name
        path.write_bytes(name.encode())
        files.append(path)
    notes = tmp_path / "notes.md"
    notes.write_text("draft notes")

    def gh(*args):
        nonlocal remote
        calls.append(args)
        if args[0] == "api":
            assert "--paginate" in args and "--slurp" in args
            return json.dumps([[remote] if remote else []])
        if args[:2] == ("release", "create"):
            assert "--draft" in args and "--verify-tag" in args
            assert "--latest=false" in args and args[args.index("--notes-file") + 1] == str(notes)
            remote = {"tag_name": tag, "draft": True, "prerelease": "--prerelease" in args, "assets": [], "html_url": "draft-url"}
        elif args[:2] == ("release", "edit"):
            assert not any(arg.startswith("--draft") for arg in args)
            if "--prerelease" in args or "--prerelease=false" in args:
                remote["prerelease"] = "--prerelease" in args
        elif args[:2] == ("release", "upload"):
            assert remote["draft"] is True
            assert all(str(path) in args for path in files)
            remote["assets"] = [{"name": path.name, "size": path.stat().st_size} for path in files]
        else:
            raise AssertionError(args)
        return ""

    monkeypatch.setattr(release, "gh", gh)
    if existing is False:
        with pytest.raises(ValueError):
            release.upload_draft("plumliu/pulsara-agent", tag, files, notes)
        assert calls and all(call[0] == "api" for call in calls)
        assert remote["draft"] is False and remote["assets"] == []
    else:
        assert release.upload_draft("plumliu/pulsara-agent", tag, files, notes) == remote["html_url"]
        assert remote["draft"] is True and remote["prerelease"] is prerelease
        assert any(call[:2] == ("release", "upload") for call in calls)
