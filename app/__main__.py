"""本机工作台入口。一个数据目录只启动一个队列，双击可重新打开页面。"""
from __future__ import annotations

import argparse
import asyncio
import errno
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import webbrowser
from contextlib import contextmanager

import uvicorn

from app.core.config import AppPaths


DEFAULT_PORT = 8766


def _running_here(port: int) -> bool:
    # 只读本机响应，不经过环境代理，也不跟随其他服务的重定向。
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        if response.status != 200:
            return False
        health = json.loads(response.read(65536))
        return health.get("model_diagnostics") is True and Path(health["db_path"]) == AppPaths.from_root().db_path
    except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False
    finally:
        connection.close()


def _stop_signal(port: int) -> Path:
    # 只允许本机文件操作发起退出，不提供可被网页触发的关闭接口。
    return AppPaths.from_root().data_dir / f".stop-workbench-{port}"


def _port_file() -> Path:
    return AppPaths.from_root().data_dir / ".workbench-port"


def _existing_port() -> int | None:
    try:
        port = int(_port_file().read_text(encoding="ascii"))
    except (OSError, ValueError):
        return None
    return port if 0 < port <= 65535 and _running_here(port) else None


@contextmanager
def _worker_lock():
    """由操作系统在进程退出时自动释放。切换备用端口前也必须先拿到这把锁。"""
    directory = AppPaths.from_root().data_dir
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".workbench.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            yield False
        else:
            yield True


def _wait_for_port(child: subprocess.Popen | None = None) -> int:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        port = _existing_port()
        if port:
            return port
        if child is not None and child.poll() is not None:
            break
        time.sleep(0.15)
    raise OSError(f'工作台未就绪。请在工作台目录用 "{sys.executable}" -m app 查看启动信息。')


def _show(port: int, open_browser: bool) -> bool:
    url = f"http://127.0.0.1:{port}/"
    print(f"工作台地址  {url}", flush=True)
    if open_browser:
        try:
            if webbrowser.open(url) is not False:
                return True
        except (webbrowser.Error, OSError):
            pass
        print("未能打开默认浏览器，请复制上方地址手动访问。", flush=True)
        return False
    return True


async def serve(port: int = DEFAULT_PORT, *, open_browser: bool = True) -> None:
    with _worker_lock() as owner, socket.socket() as listener:
        if not owner:
            existing = await asyncio.to_thread(_wait_for_port)
            await asyncio.to_thread(_show, existing, open_browser)
            return
        marker = _port_file()
        marker.unlink(missing_ok=True)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as exc:
            if not port or exc.errno not in (errno.EADDRINUSE, errno.EACCES):
                raise
            if await asyncio.to_thread(_running_here, port):
                await asyncio.to_thread(_show, port, open_browser)
                return
            listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        signal = _stop_signal(port)
        signal.unlink(missing_ok=True)
        config = uvicorn.Config("app.main:app", host="127.0.0.1", port=port, access_log=False)
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started and not task.done():
                await asyncio.sleep(0.05)
            if not server.started:
                await task
                raise OSError("本机服务未能启动。")
            staging = marker.with_suffix(".tmp")
            staging.write_text(str(port), encoding="ascii")
            staging.replace(marker)
            print("工作台已启动，按 Ctrl+C 退出。", flush=True)
            await asyncio.to_thread(_show, port, open_browser)
            while not task.done():
                if signal.exists():
                    server.should_exit = True
                    break
                await asyncio.wait({task}, timeout=0.4)
            await task
        finally:
            if not task.done():
                server.should_exit = True
                await task
            marker.unlink(missing_ok=True)
            signal.unlink(missing_ok=True)


def desktop(port: int, open_browser: bool) -> bool:
    running = _existing_port()
    if not running:
        child = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-m", "app", "--no-browser", "--port", str(port)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt",
        )
        try:
            running = _wait_for_port(child)
        except OSError:
            # 兼容尚未写入端口文件的旧版前台实例。
            if not port or not _running_here(port):
                raise
            running = port
    return _show(running, open_browser)


def stop(port: int = DEFAULT_PORT) -> None:
    running = _existing_port()
    if not running:
        if not port or not _running_here(port):
            print("没有发现本目录启动的工作台。")
            return
        running = port
    signal = _stop_signal(running)
    signal.touch()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not signal.exists() and not _running_here(running):
            print("工作台已退出。")
            return
        time.sleep(0.2)
    raise OSError("已请求停止，仍未确认退出。手动运行的 Uvicorn 请在原窗口按 Ctrl+C。")


def main() -> None:
    parser = argparse.ArgumentParser(description="本机课程工作台")
    parser.add_argument("--no-browser", action="store_true", help="不打开浏览器")
    parser.add_argument("--port", default=DEFAULT_PORT, type=int, help="首选端口，0 表示自动选择")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--desktop", action="store_true", help="在后台运行工作台")
    mode.add_argument("--stop", action="store_true", help="停止当前数据目录的工作台")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("端口范围为 0 到 65535")
    try:
        if args.stop:
            stop(args.port)
        elif args.desktop:
            if not desktop(args.port, not args.no_browser):
                raise SystemExit(1)
        else:
            asyncio.run(serve(args.port, open_browser=not args.no_browser))
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        print(f"工作台操作失败。{exc}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
