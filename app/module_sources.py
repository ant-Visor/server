import io
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


def is_module_code(path: PurePosixPath) -> bool:
  return (
    not path.is_absolute()
    and ".." not in path.parts
    and path.suffix == ".py"
    and path.parts[0] != "tests"
    and not any(part.startswith(".") or part == "__pycache__" for part in path.parts[:-1])
  )


def _git(module_path: Path, *args: str) -> bytes:
  if not (module_path / ".git").exists():
    raise ValueError(f"Модуль {module_path.name}: нужен отдельный Git-репозиторий")
  try:
    result = subprocess.run(
      ["git", "-c", f"safe.directory={module_path.resolve()}", "-C", str(module_path), *args],
      check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
    )
  except (OSError, subprocess.SubprocessError) as exc:
    raise ValueError(f"Не удалось прочитать Git-источник модуля {module_path.name}") from exc
  return result.stdout


def module_revision(module_path: Path) -> dict[str, str]:
  commit = _git(module_path, "rev-parse", "--verify", "HEAD").decode().strip()
  message = _git(module_path, "log", "-1", "--format=%s", commit).decode("utf-8", errors="replace").strip()
  return {"commit": commit, "message": message}


@dataclass
class ModuleSource:
  commit: str
  files: dict[Path, bytes]


def snapshot_module(module_path: Path) -> ModuleSource:
  """Read a single committed revision, even if git pull runs during the copy."""
  revision = module_revision(module_path)
  archive = _git(module_path, "archive", "--format=tar", revision["commit"])
  files = {}
  with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
    for member in tar:
      relative = PurePosixPath(member.name)
      if not is_module_code(relative):
        continue
      if not member.isfile():
        raise ValueError(f"Модуль {module_path.name}: код должен быть обычным файлом: {member.name}")
      files[Path(*relative.parts)] = tar.extractfile(member).read()
  if Path("__init__.py") not in files:
    raise ValueError(f"Модуль {module_path.name}: __init__.py отсутствует в коммите")
  return ModuleSource(commit=revision["commit"], files=files)
