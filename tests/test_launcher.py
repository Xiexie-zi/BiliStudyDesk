import asyncio
from urllib.request import ProxyHandler, build_opener

from app import __main__ as launcher


def test_launcher_opens_ready_workbench_and_stops(monkeypatch):
    servers = []
    opened = []
    server_type = launcher.uvicorn.Server

    def make_server(config):
        servers.append(server_type(config))
        return servers[-1]

    def check_page(url):
        # 实际绑定系统分配的本机端口，替代打开用户的浏览器。
        try:
            assert url.startswith("http://127.0.0.1:")
            with build_opener(ProxyHandler({})).open(url, timeout=5) as response:
                assert "BiliStudyDesk" in response.read().decode("utf-8")
            opened.append(url)
        finally:
            servers[0].should_exit = True

    monkeypatch.setattr(launcher.uvicorn, "Server", make_server)
    monkeypatch.setattr(launcher.webbrowser, "open", check_page)
    asyncio.run(asyncio.wait_for(launcher.serve(port=0), timeout=12))
    assert len(opened) == 1


def test_background_launcher_reopens_existing_and_exits_on_local_signal(monkeypatch):
    import socket

    async def check():
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        opened = []
        monkeypatch.setattr(launcher.webbrowser, "open", opened.append)
        server = asyncio.create_task(launcher.serve(port, open_browser=False))
        for _ in range(80):
            if await asyncio.to_thread(launcher._running_here, port):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("后台工作台未就绪")
        assert not opened
        # 双击启动时，端口已有同目录的工作台，仅重新打开页面。
        await asyncio.to_thread(asyncio.run, launcher.serve(port))
        assert opened == [f"http://127.0.0.1:{port}/"]
        launcher._stop_signal(port).touch()
        await server
        assert not launcher._stop_signal(port).exists()
        assert not launcher._running_here(port)

    asyncio.run(asyncio.wait_for(check(), timeout=15))


def test_port_conflict_uses_free_port_and_reopens_without_restarting(monkeypatch):
    import socket

    async def check():
        opened = []
        monkeypatch.setattr(launcher.webbrowser, "open", opened.append)
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            unavailable = other.getsockname()[1]
            server = asyncio.create_task(launcher.serve(unavailable, open_browser=False))
            try:
                port = await asyncio.to_thread(launcher._wait_for_port)
                assert port != unavailable and not opened
                await launcher.serve(0)
                assert opened == [f"http://127.0.0.1:{port}/"]
                assert await asyncio.to_thread(launcher.desktop, unavailable, True)
                assert opened == [f"http://127.0.0.1:{port}/"] * 2
                assert not launcher._stop_signal(unavailable).exists()
            finally:
                await asyncio.to_thread(launcher.stop, unavailable)
                await server
            assert not launcher._port_file().exists()
            assert not launcher._stop_signal(port).exists()
            assert other.getsockname()[1] == unavailable

    asyncio.run(asyncio.wait_for(check(), timeout=20))


def test_invalid_or_stale_marker_does_not_claim_another_workbench(monkeypatch):
    marker = launcher._port_file()
    marker.parent.mkdir(exist_ok=True, parents=True)
    monkeypatch.setattr(launcher, "_running_here", lambda port: False)
    for invalid in ["not a number", "65536", "0", "1234"]:
        marker.write_text(invalid, encoding="ascii")
        assert launcher._existing_port() is None
    marker.unlink()
