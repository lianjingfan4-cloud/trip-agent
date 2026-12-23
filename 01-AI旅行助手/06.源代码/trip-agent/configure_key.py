"""Interactive, local-only credential setup. Accept no secret on the command line."""

import argparse
import getpass
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from trip.gateway import KEY_FILES, PROVIDER, REPO, valid_amap_key, valid_key


def save_key(provider, value):
    if provider not in KEY_FILES:
        raise ValueError("不支持的服务")
    if provider == "amap" and not valid_amap_key(value):
        raise ValueError("请粘贴高德 Web 服务的 32 位 Key，检查是否误填了应用名、引号或安全密钥。")
    directory = (Path.home() / ".trip-agent").resolve()
    if directory.is_relative_to(REPO) or not valid_key(value):
        raise ValueError("路径或密钥格式错误，密钥必须为单行且不含空格。")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / (provider + ".key")
    if path.exists() and input(f"已有 {provider} 密钥，输入 yes 确认替换 > ").strip() != "yes":
        return None
    with NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False) as tmp:
        tmp.write(value + "\n")
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="为 Trip Agent 配置本机密钥")
    parser.add_argument("provider", nargs="?", choices=list(KEY_FILES), default=PROVIDER)
    provider = parser.parse_args().provider
    if not sys.stdin.isatty():
        sys.exit("请从本机交互式终端运行，避免在命令历史中留下密钥。")
    try:
        path = save_key(
            provider, getpass.getpass(f"输入 {provider} API Key（不显示内容）> ").strip()
        )
    except (ValueError, OSError) as error:
        sys.exit(str(error))
    print("已保存到 " + str(path) + "，刷新页面即可使用。" if path else "已取消。")
