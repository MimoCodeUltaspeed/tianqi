"""vision 图片消息构造测试（L2）。"""
from __future__ import annotations

from agent import vision


def test_find_image_paths(tmp_path):
    img = tmp_path / "shot.png"
    img.write_bytes(b"fake-png")
    jpg = tmp_path / "pic.jpg"
    jpg.write_bytes(b"fake-jpg")
    text = f"看看这两张\n{img}\n'{jpg}'\n{tmp_path / 'no.txt'}"
    paths = vision.find_image_paths(text)
    assert len(paths) == 2
    assert paths[0].endswith("shot.png")
    assert paths[1].endswith("pic.jpg")  # 引号可剥离


def test_find_image_paths_ignores_nonexistent(tmp_path):
    assert vision.find_image_paths(str(tmp_path / "ghost.png")) == []
    assert vision.find_image_paths("没有图片的普通文本") == []


def test_build_image_part(tmp_path):
    img = tmp_path / "a.webp"
    img.write_bytes(b"RIFFdata")
    part = vision.build_image_part(str(img))
    assert part["type"] == "image_url"
    assert part["image_url"]["url"].startswith("data:image/webp;base64,")


def test_build_image_part_rejects_bad_ext(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    import pytest
    with pytest.raises(ValueError, match="不支持"):
        vision.build_image_part(str(f))


def test_build_image_part_size_cap(tmp_path, monkeypatch):
    img = tmp_path / "big.png"
    img.write_bytes(b"x" * 100)
    monkeypatch.setattr(vision, "MAX_IMAGE_BYTES", 10)
    import pytest
    with pytest.raises(ValueError, match="过大"):
        vision.build_image_part(str(img))


def test_attach_images_identity_when_none():
    task = "普通问题，没有图片"
    assert vision.attach_images(task) == task


def test_attach_images_builds_parts(tmp_path):
    img = tmp_path / "s.png"
    img.write_bytes(b"png")
    task = f"这张图是什么\n{img}"
    content = vision.attach_images(task)
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert task in content[0]["text"]
    assert content[1]["type"] == "image_url"
    assert "base64" in content[1]["image_url"]["url"]


def test_attach_images_notes_failure(tmp_path, monkeypatch):
    img = tmp_path / "s.png"
    img.write_bytes(b"png")
    monkeypatch.setattr(vision, "MAX_IMAGE_BYTES", 2)
    content = vision.attach_images(f"看图\n{img}")
    assert isinstance(content, list)
    assert len(content) == 1  # 图被拒，只剩文本
    assert "图片未附带" in content[0]["text"]
