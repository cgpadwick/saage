"""greenfield_ml/setup_env.py installs a forkserver multiprocessing default.

With the default fork start method, DataLoader workers forked from a parent
whose torch/OpenMP thread pool is already running can deadlock when a transform
runs a torch op (seen with ElasticTransform: both workers stuck in gaussian_blur,
the run hung at 0% CPU). The agent writes train.py, so the default lives in the
workspace venv: a .pth line imports a tiny module that sets forkserver at
interpreter start-up.
"""
import importlib.util
import os
import subprocess
import sys
import venv
from pathlib import Path

import pytest

SETUP_ENV = Path(__file__).resolve().parent.parent / "flows" / "greenfield_ml" / "setup_env.py"
posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows already defaults to spawn")


def _load():
    spec = importlib.util.spec_from_file_location("gf_setup_env", SETUP_ENV)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def fresh_venv(tmp_path_factory):
    path = tmp_path_factory.mktemp("venv") / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(path)
    return path


def _start_method(py: Path, env: dict | None = None) -> str:
    return subprocess.run([str(py), "-c", "import multiprocessing as m; print(m.get_start_method())"],
                          capture_output=True, text=True, check=True, env=env).stdout.strip()


@posix_only
def test_installed_default_makes_every_interpreter_use_forkserver(fresh_venv):
    mod = _load()
    py = mod.venv_bin(fresh_venv, "python")
    assert _start_method(py) != "forkserver" or sys.platform != "linux"
    written = mod.install_forkserver_default(py)
    assert written is not None and written.name == "saage_mp_default.py"
    assert (written.parent / "saage_mp_default.pth").read_text().strip() == "import saage_mp_default"
    assert _start_method(py) == "forkserver"


@posix_only
def test_install_is_idempotent(fresh_venv):
    mod = _load()
    py = mod.venv_bin(fresh_venv, "python")
    first = mod.install_forkserver_default(py)
    second = mod.install_forkserver_default(py)
    assert first == second
    assert _start_method(py) == "forkserver"


@posix_only
def test_a_script_that_set_its_own_start_method_still_runs(fresh_venv):
    # a train.py that explicitly picks a method must not crash on start-up
    mod = _load()
    py = mod.venv_bin(fresh_venv, "python")
    mod.install_forkserver_default(py)
    code = ("import multiprocessing as m\n"
            "m.set_start_method('spawn', force=True)\n"
            "print(m.get_start_method())\n")
    out = subprocess.run([str(py), "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "spawn"


def test_opt_out_and_windows_skip(monkeypatch, fresh_venv):
    mod = _load()
    monkeypatch.setenv("SAAGE_NO_FORKSERVER_DEFAULT", "1")
    assert mod.install_forkserver_default(mod.venv_bin(fresh_venv, "python")) is None


def test_implement_skill_requires_a_main_guard():
    # forkserver re-imports the main module in each worker, so train.py and
    # evaluate.py must keep their work under the main guard
    skill = (SETUP_ENV.parent / "implement" / "skill.md").read_text()
    assert 'if __name__ == "__main__":' in skill
