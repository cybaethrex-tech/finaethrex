"""The sample-data generator never deletes a directory it did not write.

It writes into a new directory beside the target and swaps it into place. It replaces
an existing target only if the target holds its marker file, and refuses outright a
target that is the repository root, the home directory, a filesystem root, or the
current directory or one of its ancestors."""

from pathlib import Path

import pytest

from tests.pipeline.helpers import ROOT
from tests.pipeline.test_sample_data import generator

G = generator()


def test_writes_a_new_directory_with_its_marker(tmp_path):
    out = tmp_path / "sample"
    G.write(out)
    assert (out / G.MARKER).is_file()
    assert (out / "manifest.json").is_file()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sample"]  # no temp dir left


def test_replaces_a_directory_it_wrote_and_drops_stale_files(tmp_path):
    out = tmp_path / "sample"
    G.write(out)
    (out / "bars" / "OLD.csv").write_text("left over")
    G.write(out)
    assert not (out / "bars" / "OLD.csv").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sample"]


def test_refuses_an_existing_directory_without_the_marker_and_leaves_it_alone(tmp_path):
    out = tmp_path / "mine"
    out.mkdir()
    (out / "precious.txt").write_text("keep me")
    with pytest.raises(G.Refused, match="has no .* marker"):
        G.write(out)
    assert (out / "precious.txt").read_text() == "keep me"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mine"]  # no temp dir left


def test_refuses_a_file(tmp_path):
    target = tmp_path / "file"
    target.write_text("x")
    with pytest.raises(G.Refused, match="not a directory"):
        G.write(target)
    assert target.read_text() == "x"


def test_refuses_the_repository_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # so the ancestor rule is not what refuses it
    with pytest.raises(G.Refused, match="repository root"):
        G.write(ROOT)


def test_refuses_the_home_directory(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / G.MARKER).write_text("")  # even with the marker
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(G.Refused, match="home directory"):
        G.write(home)
    assert (home / G.MARKER).exists()


def test_refuses_a_filesystem_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(G.Refused, match="filesystem root"):
        G.write(Path(tmp_path.anchor))


@pytest.mark.parametrize("depth", [0, 1, 2])
def test_refuses_the_current_directory_or_an_ancestor(tmp_path, monkeypatch, depth):
    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)
    target = [deep, deep.parent, tmp_path][depth]
    (target / G.MARKER).write_text("")  # even with the marker
    monkeypatch.chdir(deep)
    with pytest.raises(G.Refused, match="current directory"):
        G.write(target)
    assert (target / G.MARKER).exists() and deep.exists()


def test_a_relative_dot_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(G.Refused, match="current directory"):
        G.write(Path("."))


def test_the_command_line_refusal_exits_with_a_message(tmp_path, monkeypatch, capsys):
    out = tmp_path / "mine"
    out.mkdir()
    monkeypatch.setattr("sys.argv", ["make_sample_data.py", "--out", str(out)])
    with pytest.raises(SystemExit) as exc:
        G.main()
    assert exc.value.code == 2
    assert "refused" in capsys.readouterr().err


def test_a_failed_swap_puts_the_previous_copy_back(tmp_path, monkeypatch):
    out = tmp_path / "sample"
    G.write(out)
    (out / "bars" / "MARK.csv").write_text("previous copy")
    real_rename = Path.rename

    def rename(self, target):
        if self.name.startswith(".sample.new-"):
            raise OSError("disk full")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(OSError, match="disk full"):
        G.write(out)
    assert (out / "bars" / "MARK.csv").read_text() == "previous copy"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sample"]
