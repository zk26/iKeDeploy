"""引导文件服务与 WinPE 脚本测试。"""

import os
import subprocess
import tempfile
from pathlib import Path


from fastapi.testclient import TestClient  # noqa: E402

from server.api.boot import BOOT_DIR  # noqa: E402
from server.main import app  # noqa: E402

client = TestClient(app)
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_boot_files_manifest():
    response = client.get("/api/v1/boot/files")
    assert response.status_code == 200
    files = response.json()["files"]
    assert len(files) == 5
    assert {f["name"] for f in files} == {"wimboot", "bootmgr", "bcd", "boot.sdi", "boot.wim"}


def test_tftp_files_manifest():
    response = client.get("/api/v1/boot/tftp-files")
    assert response.status_code == 200
    assert len(response.json()["files"]) == 3


def test_missing_file_404():
    assert client.get("/boot/boot.wim").status_code == 404


def test_unknown_file_404():
    """白名单之外的文件名一律拒绝。"""
    assert client.get("/boot/..%2F..%2Fconfig.py").status_code == 404
    assert client.get("/boot/evil.exe").status_code == 404


def test_download_and_range():
    BOOT_DIR.mkdir(parents=True, exist_ok=True)
    payload = os.urandom(2048)
    target = BOOT_DIR / "boot.wim"
    target.write_bytes(payload)
    try:
        response = client.get("/boot/boot.wim")
        assert response.status_code == 200
        assert response.content == payload
        assert response.headers["accept-ranges"] == "bytes"

        partial = client.get("/boot/boot.wim", headers={"Range": "bytes=100-199"})
        assert partial.status_code == 206
        assert partial.content == payload[100:200]
        assert partial.headers["content-range"] == "bytes 100-199/2048"

        tail = client.get("/boot/boot.wim", headers={"Range": "bytes=2000-"})
        assert tail.status_code == 206
        assert tail.content == payload[2000:]

        invalid = client.get("/boot/boot.wim", headers={"Range": "bytes=9999-"})
        assert invalid.status_code == 416
    finally:
        target.unlink()


def test_manifest_sha256_after_upload():
    BOOT_DIR.mkdir(parents=True, exist_ok=True)
    target = BOOT_DIR / "wimboot"
    target.write_bytes(b"fake-wimboot-binary")
    try:
        files = client.get("/api/v1/boot/files").json()["files"]
        entry = next(f for f in files if f["name"] == "wimboot")
        assert entry["exists"]
        assert len(entry["sha256"]) == 64
    finally:
        target.unlink()


def test_boot_catalog():
    """catalog 覆盖 9 个引导文件：download/build/builtin 三类标记齐全。"""
    response = client.get("/api/v1/boot/catalog")
    assert response.status_code == 200
    files = {f["name"]: f for f in response.json()["files"]}
    assert len(files) == 9
    assert files["bootstrap.ipxe"]["kind"] == "builtin"
    assert files["bootstrap.ipxe"]["exists"] is True  # 内置生成视为始终就绪
    for name in ("undionly.kpxe", "ipxe.efi", "ipxe32.efi", "wimboot"):
        assert files[name]["kind"] == "download"
    for name in ("bootmgr", "bcd", "boot.sdi", "boot.wim"):
        assert files[name]["kind"] == "build"
        assert files[name]["exists"] is False


def test_boot_download_rejects_non_downloadable():
    """ADK 产物（build 类）与未知文件不能在线下载。"""
    response = client.post("/api/v1/boot/download/bcd")
    assert response.status_code == 400
    assert "build_winpe" in response.json()["detail"]
    assert client.post("/api/v1/boot/download/not-exist.bin").status_code == 400


def test_boot_download_background_job(monkeypatch):
    """下载改为后台任务：接口立即返回，进度可轮询，成功后文件落盘。

    用户要求：下载/构建按钮要有进度反馈（下载中 xx% / 部署中…）。
    """
    from server.api import boot as boot_api

    # 模拟真实下载：写出合法大小的二进制内容
    def fake_fetch(url, target, timeout=120, progress=None):
        target.write_bytes(b"\x00" * 8192)
        if progress:
            progress(4096, 8192)
            progress(8192, 8192)

    monkeypatch.setattr(boot_api, "_fetch", fake_fetch)

    # 复位任务状态，避免其他用例残留
    with boot_api._dl_lock:
        boot_api._dl_state.update({"name": None, "state": "idle", "percent": None,
                                   "downloaded": 0, "detail": "", "error": ""})

    response = client.post("/api/v1/boot/download/wimboot")
    assert response.status_code == 200
    assert response.json()["started"] is True

    # 轮询至任务结束（最长 5 秒）
    import time
    final = None
    for _ in range(50):
        status = client.get("/api/v1/boot/download-status").json()
        if status["state"] != "downloading":
            final = status
            break
        time.sleep(0.1)
    assert final is not None and final["state"] == "done", final
    assert final["percent"] == 100
    assert (boot_api.BOOT_DIR / "wimboot").is_file()

    # 任务结束后可以再次发起下载；下载中再发起返回 409
    with boot_api._dl_lock:
        boot_api._dl_state.update({"name": "wimboot", "state": "downloading",
                                   "percent": None, "downloaded": 0,
                                   "detail": "", "error": ""})
    response = client.post("/api/v1/boot/download/wimboot")
    assert response.status_code == 409
    assert "已有下载任务进行中" in response.json()["detail"]
    (boot_api.BOOT_DIR / "wimboot").unlink(missing_ok=True)
    with boot_api._dl_lock:
        boot_api._dl_state.update({"name": None, "state": "idle", "percent": None,
                                   "downloaded": 0, "detail": "", "error": ""})


def test_startnet_no_hardcoded_ip():
    """规格书 §7.5：WinPE 脚本不得写死服务器 IP。"""
    content = (PROJECT_ROOT / "winpe" / "startnet.cmd").read_text(encoding="utf-8")
    assert "192.168" not in content
    assert "server.json" in content


def test_packaged_resource_layout_alignment():
    """打包资源路径必须与 electron-builder extraResources 布局对齐。

    教训：装机版曾因 _scripts_dir 指向 resources\\server\\scripts（实际落在
    resources\\scripts）导致一键部署"未找到构建脚本"；firstboot 同理。
    源码模式下 RESOURCE_BASE 必须解析到项目根，三类资源均真实存在。
    """
    from server.config import RESOURCE_BASE
    from server.deploy.winpe_auto import _scripts_dir

    assert RESOURCE_BASE == PROJECT_ROOT
    assert _scripts_dir() == RESOURCE_BASE / "scripts"
    assert (RESOURCE_BASE / "scripts" / "build_winpe.ps1").is_file()
    assert (RESOURCE_BASE / "winpe" / "firstboot" / "SetupComplete.cmd").is_file()
    assert (RESOURCE_BASE / "winpe" / "firstboot" / "Install-Agent.ps1").is_file()


def test_deploy_script_no_hardcoded_ip():
    content = (PROJECT_ROOT / "winpe" / "deploy.ps1").read_text(encoding="utf-8")
    assert "192.168" not in content
    assert "server.json" in content
    # 网络失败必须安全退出，不得继续执行
    assert "安全退出" in content


def test_powershell_scripts_syntax():
    """用 PowerShell 自身解析器校验三个脚本的语法。"""
    scripts = [
        PROJECT_ROOT / "scripts" / "build_winpe.ps1",
        PROJECT_ROOT / "scripts" / "check_environment.ps1",
        PROJECT_ROOT / "winpe" / "deploy.ps1",
    ]
    for script in scripts:
        command = (
            "$errors = $null; "
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{script}', "
            "[ref]$null, [ref]$errors); "
            "if ($errors.Count -gt 0) { $errors | ForEach-Object { $_.Message }; exit 1 }"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True, text=True, timeout=60,
        )
        assert result.returncode == 0, f"{script.name} 语法错误: {result.stdout}"
