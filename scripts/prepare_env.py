"""Windows 双击入口的依赖检查。安装仅限项目里的虚拟环境。"""
from __future__ import annotations

import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def missing_dependencies() -> list[str]:
    import tomllib

    requirements = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["dependencies"]
    missing = []
    for requirement in requirements:
        # 本项目的运行依赖都采用“名称[可选扩展]>=最低版本”。
        package, _, minimum = requirement.partition(">=")
        name = package.split("[", 1)[0]
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            missing.append(name)
            continue
        if minimum:
            def digits(version: str):
                return tuple(map(int, re.findall(r"\d+", version)[:3]))

            if digits(installed) < digits(minimum):
                missing.append(name)
    return missing


def main() -> int:
    if sys.version_info < (3, 11) or Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        print("需要项目 .venv 内的 Python 3.11 或更新版本。请参照 README 检查已有环境。")
        return 1
    missing = missing_dependencies()
    if not missing:
        return 0
    print("正在安装工作台所需的依赖，首次安装需要网络，可能需要几分钟。", flush=True)
    print("待安装或更新的组件  " + "、".join(missing), flush=True)
    return subprocess.call([sys.executable, "-m", "pip", "install", "-e", "."], cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
