from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[2]


def copy_ops_fixture(dest):
    for rel in ("Makefile", "Multisig.mk", "active/evm/foundry.toml", "scripts/task-status.schema.json"):
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, target)
    scripts_dir = dest / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.py", "*.mk"):
        for src in sorted((ROOT / "scripts").glob(pattern)):
            shutil.copy2(src, scripts_dir / src.name)
    shutil.copytree(ROOT / "scripts/ops", scripts_dir / "ops", ignore=shutil.ignore_patterns("__pycache__"), dirs_exist_ok=True)
