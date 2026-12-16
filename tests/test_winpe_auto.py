"""WinPE 一键部署模块测试：状态机、冲突保护、ADK 检测（不触发真实下载）。"""

import pytest
from fastapi.testclient import TestClient

from server.deploy import winpe_auto
from server.main import app

client = TestClient(app)


def test_status_endpoint_idle():
    response = client.get("/api/v1/boot/winpe/auto-status")
    assert response.status_code == 200
    body = response.json()
    assert set(body) >= {"stage", "message", "error"}
    assert body["stage"] in ("idle", "download", "install", "build", "done", "error")


def test_copype_path_detection():
    # 测试环境未装 ADK 应返回 None；装了则返回存在的路径
    result = winpe_auto.copype_path()
    if result is not None:
        assert result.is_file()


def test_start_conflict_rejected(monkeypatch):
    """任务进行中时再次启动必须被拒绝（409）。"""
    monkeypatch.setattr(winpe_auto, "_state",
                        {"stage": "install", "message": "", "error": "", "updated_at": ""})
    with pytest.raises(ValueError):
        winpe_auto.start()
    # 恢复后可再次启动（启动线程前先 patch 掉 worker，避免真实下载）
    monkeypatch.setattr(winpe_auto, "_state",
                        {"stage": "idle", "message": "", "error": "", "updated_at": ""})
    monkeypatch.setattr(winpe_auto, "_worker", lambda: None)
    result = winpe_auto.start()
    assert result["stage"] == "download"
    winpe_auto._thread.join(timeout=5)


def test_local_ip_detection():
    ip = winpe_auto._local_ip()
    assert ip.count(".") == 3


def test_install_ok_codes():
    """0 视为成功；3010/1641（成功但需重启）也视为成功；真实失败码不放过。"""
    assert winpe_auto._install_ok(0)
    assert winpe_auto._install_ok(3010)
    assert winpe_auto._install_ok(1641)
    assert not winpe_auto._install_ok(5)
    assert not winpe_auto._install_ok(1603)
    assert not winpe_auto._install_ok(-1073741510)


def test_auto_download_bootfiles(monkeypatch, tmp_path):
    """已存在的文件跳过；缺失的逐个下载；失败仅记录不抛异常。"""
    import server.api.boot as boot_mod

    tftp_dir = tmp_path / "tftp"
    http_dir = tmp_path / "http" / "boot"
    tftp_dir.mkdir(parents=True)
    http_dir.mkdir(parents=True)
    (tftp_dir / "undionly.kpxe").write_bytes(b"exist")
    monkeypatch.setattr(boot_mod, "TFTP_DIR", tftp_dir)
    monkeypatch.setattr(boot_mod, "BOOT_DIR", http_dir)
    attempted = []
    monkeypatch.setattr(boot_mod, "download_bootfile",
                        lambda name: attempted.append(name))

    failed = winpe_auto._auto_download_bootfiles()

    # undionly.kpxe 已存在不重复下载；iPXE 两个 + wimboot 三个缺失文件被尝试下载
    assert attempted == ["ipxe.efi", "ipxe32.efi", "wimboot"]
    assert failed == []


def test_auto_download_bootfiles_failure_tolerant(monkeypatch, tmp_path):
    """单个文件下载失败不中断，返回失败清单供提示。"""
    import server.api.boot as boot_mod

    tftp_dir = tmp_path / "tftp"
    http_dir = tmp_path / "http" / "boot"
    monkeypatch.setattr(boot_mod, "TFTP_DIR", tftp_dir)
    monkeypatch.setattr(boot_mod, "BOOT_DIR", http_dir)

    def fake_download(name):
        if name == "wimboot":
            raise RuntimeError("所有下载源均失败")
    monkeypatch.setattr(boot_mod, "download_bootfile", fake_download)

    failed = winpe_auto._auto_download_bootfiles()
    assert failed == ["wimboot"]
