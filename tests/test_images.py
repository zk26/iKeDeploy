"""镜像管理测试：DISM 输出解析、导入流程、API、校验与删除。"""

import os
import tempfile
import time
from pathlib import Path


import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server.deploy import image_manager  # noqa: E402
from server.main import app  # noqa: E402

client = TestClient(app)

DISM_SAMPLE = """
Deployment Image Servicing and Management tool
Version: 10.0.22621.2792

Details for image : C:\\install.wim

Index : 1
Name : Windows 11 Home
Description : Windows 11 Home
Version : 10.0.22631.2861
Architecture : x64

Index : 2
Name : Windows 11 Pro
Description : Windows 11 Pro
Version : 10.0.22631.2861
Architecture : x64

The operation completed successfully.
"""


def test_parse_wim_info():
    indexes = image_manager.parse_wim_info(DISM_SAMPLE)
    assert len(indexes) == 2
    assert indexes[0]["index"] == 1
    assert indexes[0]["name"] == "Windows 11 Home"
    assert indexes[1]["index"] == 2
    assert indexes[1]["version"] == "10.0.22631.2861"
    assert indexes[1]["architecture"] == "x64"


def test_import_rejects_bad_input():
    with pytest.raises(ValueError):
        image_manager.start_import("D:\\not-exist\\x.wim")
    bad = Path(tempfile.mkdtemp()) / "file.txt"
    bad.write_text("x")
    with pytest.raises(ValueError):
        image_manager.start_import(str(bad))


def test_full_import_flow(monkeypatch):
    """假 WIM + mock DISM：完整走 复制→SHA256→登记 流程。"""
    source = Path(tempfile.mkdtemp()) / "install.wim"
    source.write_bytes(os.urandom(1024 * 100))
    monkeypatch.setattr(image_manager, "get_wim_info",
                        lambda path: image_manager.parse_wim_info(DISM_SAMPLE))

    record = image_manager.start_import(str(source), image_index=2)
    assert record["status"] == "importing"

    deadline = time.time() + 15
    while time.time() < deadline:
        image = image_manager.get_image(record["id"])
        if image["status"] != "importing":
            break
        time.sleep(0.2)

    image = image_manager.get_image(record["id"])
    assert image["status"] == "ready"
    assert image["image_name"] == "Windows 11 Pro"
    assert image["image_index"] == 2
    assert image["architecture"] == "x64"
    assert image["size"] == source.stat().st_size
    assert len(image["sha256"]) == 64

    # SHA256 校验
    result = image_manager.verify_image(record["id"])
    assert result["ok"]

    # 篡改后校验必须失败
    Path(image["install_path"]).write_bytes(b"tampered")
    result = image_manager.verify_image(record["id"])
    assert not result["ok"]

    # 删除清理
    image_manager.delete_image(record["id"])
    assert image_manager.get_image(record["id"]) is None


def test_images_api(monkeypatch):
    response = client.get("/api/v1/images")
    assert response.status_code == 200
    assert "images" in response.json()

    bad = client.post("/api/v1/images/import",
                      json={"source_path": "D:\\none.wim", "image_index": 0})
    assert bad.status_code == 400

    missing = client.get("/api/v1/images/not-exist")
    assert missing.status_code == 404
