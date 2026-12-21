#!/usr/bin/env python3
"""Set up the workspace ML environment.

GPU present  -> clone cgpadwick/ml-frameworks and `poetry install --no-root` the
                chosen CUDA stack into the workspace venv (curated stack).
No GPU       -> lean CPU fallback: torch (cpu wheels) + the same tabular/EDA toolkit.
Idempotent: once `import torch` works in the venv, re-running is a fast no-op.

SECURITY: on a GPU box this fetches and runs third-party code (a `poetry install`
can execute arbitrary build steps). Pass `--ref <tag|branch>` to pin ml-frameworks
to a revision you trust instead of tracking its default branch, and run untrusted
flows inside a container/VM.

Invoked by the flow's `setup` command:
    python3 "{flow_dir}/setup_env.py" --workspace "{workspace}" --venv "{venv}" --stack "{ml_stack}"
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ML_FRAMEWORKS_URL = "https://github.com/cgpadwick/ml-frameworks.git"
CPU_TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
# CPU-fallback base — mirrors the ml-frameworks base stack (minus CUDA).
CPU_TOOLKIT = ["numpy<2.0.0", "scipy", "pandas", "scikit-learn", "joblib",
               "matplotlib", "seaborn", "tqdm", "pydantic", "pyyaml", "rich", "pytest"]


def run(cmd, **kw):
    print("+", " ".join(map(str, cmd)), flush=True)
    subprocess.run(cmd, check=True, **kw)


def venv_bin(venv: Path, name: str) -> Path:
    """Path to an executable inside the venv, handling both layouts
    (POSIX `bin/`, Windows `Scripts/` + `.exe`)."""
    if os.name == "nt":
        return venv / "Scripts" / f"{name}.exe"
    return venv / "bin" / name


def have_gpu() -> bool:
    if os.environ.get("SAAGE_FORCE_CPU"):           # escape hatch for testing
        return False
    if not shutil.which("nvidia-smi"):
        return False
    return subprocess.run(["nvidia-smi"], capture_output=True).returncode == 0


def torch_ok(py: Path) -> bool:
    if not py.exists():
        return False
    return subprocess.run([str(py), "-c", "import torch, sklearn, pytest"],
                          capture_output=True).returncode == 0


def torch_report(py: Path) -> str:
    return subprocess.run(
        [str(py), "-c", "import torch; print(torch.__version__, 'cuda', torch.cuda.is_available())"],
        capture_output=True, text=True).stdout.strip()


def install_gpu_stack(venv: Path, pip: Path, stack: str, extras: str, cache: Path,
                      ref: str | None = None):
    """Clone ml-frameworks (pinned to `ref` if given) and poetry-install the
    chosen stack into `venv`. This fetches and runs remote code — see the module
    SECURITY note; prefer pinning `ref` to a trusted tag/branch."""
    print(f"[setup_env] fetching and executing remote code from {ML_FRAMEWORKS_URL} "
          f"(ref={ref or 'default branch — consider pinning --ref'})", file=sys.stderr)
    cache.mkdir(parents=True, exist_ok=True)
    repo = cache / "ml-frameworks"
    if not repo.exists():
        branch = ["--branch", ref] if ref else []   # --branch accepts a tag or branch
        run(["git", "clone", "--depth", "1", *branch, ML_FRAMEWORKS_URL, str(repo)])
    elif ref:                                        # refresh to the pinned revision
        run(["git", "-C", str(repo), "fetch", "--depth", "1", "--quiet", "origin", ref])
        run(["git", "-C", str(repo), "checkout", "--quiet", "FETCH_HEAD"])
    else:                                            # unpinned: track the default branch
        run(["git", "-C", str(repo), "pull", "--ff-only", "--quiet"])
    stack_dir = repo / "stacks" / stack
    if not stack_dir.is_dir():
        avail = ", ".join(p.name for p in (repo / "stacks").iterdir())
        sys.exit(f"unknown ml-frameworks stack {stack!r}; available: {avail}")
    run([str(pip), "install", "--quiet", "poetry"])
    # virtualenvs.create=false + VIRTUAL_ENV on the workspace venv makes poetry
    # install the stack into OUR venv rather than spinning up its own.
    env = os.environ.copy()
    env["VIRTUAL_ENV"] = str(venv)
    env["PATH"] = f"{venv_bin(venv, 'python').parent}{os.pathsep}" + env.get("PATH", "")
    env["POETRY_VIRTUALENVS_CREATE"] = "false"
    extra_flags = [f for e in extras.split() for f in ("-E", e)]
    run([str(venv_bin(venv, "poetry")), "install", "--no-root", *extra_flags],
        cwd=str(stack_dir), env=env)


# Installed into the workspace venv so EVERY interpreter it starts defaults
# multiprocessing to forkserver. With the default fork, DataLoader workers forked
# from a parent whose torch/OpenMP thread pool is already running can deadlock as
# soon as a transform runs a torch op (seen with ElasticTransform: workers stuck
# in gaussian_blur, run hung at 0% CPU). The agent writes train.py, so the fix
# lives in the environment, not in its code. A .pth line imports the module at
# startup (no sitecustomize.py to clobber); opt out with
# SAAGE_NO_FORKSERVER_DEFAULT=1. POSIX only: Windows already uses spawn.
MP_DEFAULT_MODULE = "saage_mp_default"
MP_DEFAULT_SOURCE = (
    "import multiprocessing\n"
    "try:\n"
    "    multiprocessing.set_start_method('forkserver')\n"
    "except (RuntimeError, ValueError):\n"
    "    pass\n"
)


def install_forkserver_default(py: Path) -> Path | None:
    """Write the forkserver default into the venv's site-packages; idempotent.

    Returns the module path written, or None when skipped (Windows, opt-out, or
    an interpreter that can't report its site-packages)."""
    if os.name == "nt" or os.environ.get("SAAGE_NO_FORKSERVER_DEFAULT"):
        return None
    r = subprocess.run([str(py), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                       capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    site = Path(r.stdout.strip())
    site.mkdir(parents=True, exist_ok=True)
    module = site / f"{MP_DEFAULT_MODULE}.py"
    module.write_text(MP_DEFAULT_SOURCE)
    (site / f"{MP_DEFAULT_MODULE}.pth").write_text(f"import {MP_DEFAULT_MODULE}\n")
    return module


def install_cpu_fallback(pip: Path):
    run([str(pip), "install", "--quiet", "torch", "torchvision",
         "--index-url", CPU_TORCH_INDEX])
    run([str(pip), "install", "--quiet", *CPU_TOOLKIT])


def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--venv", default=".venv")
    ap.add_argument("--stack", default="pytorch-cu121")
    ap.add_argument("--extras", default="")        # e.g. "training vision"
    ap.add_argument("--ref", default=None,         # pin ml-frameworks to a tag/branch
                    help="pin ml-frameworks to a trusted tag or branch (recommended)")
    ap.add_argument("--cache", default=str(Path.home() / ".cache" / "saage"))
    args = ap.parse_args()

    ws = Path(args.workspace).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    venv = Path(args.venv)
    if not venv.is_absolute():
        venv = ws / venv
    py = venv_bin(venv, "python")

    if torch_ok(py):
        if install_forkserver_default(py):
            print("multiprocessing default: forkserver")
        print("setup ok (cached):", torch_report(py))
        return

    if not py.exists():
        run([sys.executable, "-m", "venv", str(venv)])
    pip = venv_bin(venv, "pip")
    # python -m pip, not pip.exe: on Windows pip refuses to modify itself
    # when launched via its own exe
    run([str(py), "-m", "pip", "install", "--quiet", "--upgrade", "pip"])

    if have_gpu():
        print("GPU detected -> ml-frameworks stack:", args.stack)
        install_gpu_stack(venv, pip, args.stack, args.extras, Path(args.cache),
                          ref=args.ref)
    else:
        print("no GPU -> CPU fallback (torch cpu wheels + toolkit)")
        install_cpu_fallback(pip)

    if install_forkserver_default(py):
        print("multiprocessing default: forkserver")
    print("setup ok:", torch_report(py))


if __name__ == "__main__":
    main()
